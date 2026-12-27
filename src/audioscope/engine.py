from __future__ import annotations

import asyncio
import json
import math
import time
from typing import Any

import numpy as np
from aiohttp import web

from .devices import AudioInput, activate_input, discover_inputs, watch_pactl_events
from .dsp import ScopeDSP


class AudioScopeEngine:
    def __init__(self, sample_rate: int = 48000) -> None:
        self.sample_rate = sample_rate
        self.dsp = ScopeDSP(sample_rate=sample_rate)

        self.inputs: list[AudioInput] = []
        self.active_input_id: str | None = None
        self.active_source_name: str | None = None

        self.auto_attach: bool = True
        self.auto_threshold_db: float = -45.0
        self.status_reason: str = "Scanning inputs..."

        self.clients: set[web.WebSocketResponse] = set()

        # Live RMS tracking keyed by input.id
        self._rms_by_id: dict[str, float] = {}
        self._last_signal_time: float = time.monotonic()
        self._last_switch_time: float = 0.0
        self._prev_availability: dict[str, str] = {}
        self._prev_ids: set[str] = set()

        # Subprocess & task handles
        self._capture_task: asyncio.Task | None = None
        self._capture_proc: asyncio.subprocess.Process | None = None
        self._probe_tasks: dict[str, asyncio.Task] = {}  # keyed by source_name
        self._bg_tasks: list[asyncio.Task] = []
        self._attach_lock = asyncio.Lock()
        self._refresh_debounce: asyncio.Task | None = None
        self._running = False

    async def start(self) -> None:
        self._running = True
        await self.refresh_inputs(initial=True)

        # Initial auto-attach
        if self.auto_attach and not self.active_input_id:
            best = self._pick_initial_input()
            if best:
                await self.attach_input(best.id, reason=f"Auto-attached: {best.label}", keep_auto=True)

        self._bg_tasks = [
            asyncio.create_task(self._broadcast_loop(), name="broadcast-loop"),
            asyncio.create_task(self._auto_detect_loop(), name="auto-detect-loop"),
            asyncio.create_task(watch_pactl_events(self._on_pactl_event), name="pactl-watch"),
        ]

    async def stop(self) -> None:
        self._running = False
        for t in self._bg_tasks:
            t.cancel()
        await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()

        await self._stop_capture()
        await self._stop_all_probes()

    def _pick_initial_input(self) -> AudioInput | None:
        physical = [i for i in self.inputs if not i.is_monitor]
        # Prefer available (plugged), then unknown (ready USB/wireless), never unavailable
        for avail in ("available", "unknown"):
            for inp in physical:
                if inp.availability == avail and inp.source_name:
                    return inp
        for inp in physical:
            if inp.source_name:
                return inp
        return physical[0] if physical else (self.inputs[0] if self.inputs else None)

    async def _on_pactl_event(self, _event: str) -> None:
        # Debounce bursts of pactl events (e.g. USB plug creates card + sink + source)
        if self._refresh_debounce and not self._refresh_debounce.done():
            self._refresh_debounce.cancel()

        async def _delayed() -> None:
            await asyncio.sleep(0.25)
            await self.refresh_inputs(initial=False)

        self._refresh_debounce = asyncio.create_task(_delayed())

    async def refresh_inputs(self, initial: bool = False) -> None:
        discovered = await asyncio.to_thread(discover_inputs)

        # Preserve last measured RMS values
        for inp in discovered:
            if inp.id in self._rms_by_id:
                inp.rms_db = self._rms_by_id[inp.id]
                inp.signal_present = inp.rms_db >= self.auto_threshold_db

        # Detect newly plugged jack or newly connected USB/wireless device
        newly_plugged: AudioInput | None = None
        if not initial:
            for inp in discovered:
                if inp.is_monitor:
                    continue
                prev_av = self._prev_availability.get(inp.id)
                if inp.id not in self._prev_ids and inp.availability != "unavailable":
                    newly_plugged = inp
                    break
                if prev_av == "unavailable" and inp.availability == "available":
                    newly_plugged = inp
                    break

        self._prev_availability = {i.id: i.availability for i in discovered}
        self._prev_ids = {i.id for i in discovered}
        self.inputs = discovered

        # Sync background level probes for physical sources
        await self._sync_probes()

        # If current active input disappeared, re-attach if auto_attach is on
        active_exists = any(i.id == self.active_input_id for i in self.inputs)
        if newly_plugged and self.auto_attach:
            reason = (
                f"Auto-attached (jack detected): {newly_plugged.label}"
                if newly_plugged.group == "Motherboard Analog"
                else f"Auto-attached (device connected): {newly_plugged.label}"
            )
            await self.attach_input(newly_plugged.id, reason=reason, keep_auto=True)
        elif self.active_input_id and not active_exists:
            await self._stop_capture()
            self.active_input_id = None
            self.active_source_name = None
            self.status_reason = "Active input disconnected"
            if self.auto_attach:
                fallback = self._pick_initial_input()
                if fallback:
                    await self.attach_input(
                        fallback.id,
                        reason=f"Auto-attached (fallback): {fallback.label}",
                        keep_auto=True,
                    )

        await self.broadcast_state()

    async def attach_input(
        self,
        input_id: str,
        reason: str | None = None,
        keep_auto: bool = False,
    ) -> bool:
        async with self._attach_lock:
            target = next((i for i in self.inputs if i.id == input_id), None)
            if target is None:
                return False

            if not keep_auto:
                self.auto_attach = False

            source_name = await activate_input(target)
            if not source_name:
                self.status_reason = f"Could not activate {target.label}"
                await self.broadcast_state()
                return False

            # Refresh list so newly activated card source/port is reflected
            refreshed = await asyncio.to_thread(discover_inputs)
            for inp in refreshed:
                if inp.id in self._rms_by_id:
                    inp.rms_db = self._rms_by_id[inp.id]
                    inp.signal_present = inp.rms_db >= self.auto_threshold_db
            self.inputs = refreshed
            self._prev_availability = {i.id: i.availability for i in refreshed}
            self._prev_ids = {i.id for i in refreshed}

            # Stop probe on this source if running (we're about to capture it directly)
            await self._stop_probe(source_name)
            await self._stop_capture()

            self.active_input_id = target.id
            self.active_source_name = source_name
            self.status_reason = reason or f"Manual: {target.label}"
            self._last_switch_time = time.monotonic()
            self._last_signal_time = time.monotonic()
            self.dsp.reset_buffer()

            self._capture_task = asyncio.create_task(
                self._capture_loop(target.id, source_name),
                name=f"capture-{source_name}",
            )
            await self._sync_probes()
            await self.broadcast_state()
            return True

    async def set_auto_attach(self, enabled: bool) -> None:
        self.auto_attach = bool(enabled)
        if self.auto_attach:
            self.status_reason = "Auto-detect active · listening on all inputs"
            # Immediately check if another physical input has a strong signal
            await self._maybe_auto_switch(force=True)
        else:
            active = next((i for i in self.inputs if i.id == self.active_input_id), None)
            self.status_reason = f"Manual: {active.label}" if active else "Manual mode"
        await self.broadcast_state()

    async def set_auto_threshold(self, db: float) -> None:
        self.auto_threshold_db = float(np.clip(db, -80.0, -5.0))
        await self.broadcast_state()

    async def _stop_capture(self) -> None:
        if self._capture_task and not self._capture_task.done():
            self._capture_task.cancel()
            try:
                await self._capture_task
            except asyncio.CancelledError:
                pass
        self._capture_task = None
        if self._capture_proc and self._capture_proc.returncode is None:
            try:
                self._capture_proc.terminate()
                await asyncio.wait_for(self._capture_proc.wait(), timeout=1.0)
            except Exception:
                try:
                    self._capture_proc.kill()
                except Exception:
                    pass
        self._capture_proc = None

    async def _capture_loop(self, input_id: str, source_name: str) -> None:
        chunk_samples = 512
        chunk_bytes = chunk_samples * 4  # float32le
        while self._running:
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    "parec",
                    "--format=float32le",
                    f"--rate={self.sample_rate}",
                    "--channels=1",
                    "--latency-msec=12",
                    "-d",
                    source_name,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                self._capture_proc = proc
                assert proc.stdout is not None
                while True:
                    raw = await proc.stdout.readexactly(chunk_bytes)
                    samples = np.frombuffer(raw, dtype=np.float32)
                    self.dsp.push_samples(samples)
                    # Update live RMS for active input
                    rms = float(np.sqrt(np.mean(samples * samples)))
                    rms_db = round(20.0 * math.log10(max(rms, 1e-6)), 1)
                    self._rms_by_id[input_id] = rms_db
                    if rms_db >= self.auto_threshold_db:
                        self._last_signal_time = time.monotonic()
            except asyncio.CancelledError:
                if proc and proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=1.0)
                    except Exception:
                        proc.kill()
                raise
            except (asyncio.IncompleteReadError, Exception):
                if proc and proc.returncode is None:
                    proc.terminate()
                await asyncio.sleep(0.5)

    async def _sync_probes(self) -> None:
        # Probe every active physical source that is NOT currently being captured as the main source
        wanted_sources: dict[str, list[str]] = {}
        for inp in self.inputs:
            if inp.is_monitor or not inp.source_name:
                continue
            if inp.source_name == self.active_source_name:
                continue
            if inp.availability == "unavailable":
                continue
            # Only probe the currently active port on a multi-port source so we don't duplicate
            if not inp.is_active_port:
                continue
            wanted_sources.setdefault(inp.source_name, []).append(inp.id)

        # Stop unneeded probes
        for src in list(self._probe_tasks.keys()):
            if src not in wanted_sources:
                await self._stop_probe(src)

        # Start missing probes
        for src, ids in wanted_sources.items():
            if src not in self._probe_tasks or self._probe_tasks[src].done():
                self._probe_tasks[src] = asyncio.create_task(
                    self._probe_loop(src, ids[0]),
                    name=f"probe-{src}",
                )

    async def _stop_probe(self, source_name: str) -> None:
        task = self._probe_tasks.pop(source_name, None)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _stop_all_probes(self) -> None:
        for src in list(self._probe_tasks.keys()):
            await self._stop_probe(src)

    async def _probe_loop(self, source_name: str, input_id: str) -> None:
        # Lightweight 16 kHz RMS meter probe for background auto-detect
        chunk_bytes = 1600 * 4  # 100ms @ 16kHz
        while self._running:
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    "parec",
                    "--format=float32le",
                    "--rate=16000",
                    "--channels=1",
                    "--latency-msec=60",
                    "-d",
                    source_name,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                assert proc.stdout is not None
                while True:
                    raw = await proc.stdout.readexactly(chunk_bytes)
                    samples = np.frombuffer(raw, dtype=np.float32)
                    samples = samples - float(np.mean(samples))
                    rms = float(np.sqrt(np.mean(samples * samples)))
                    rms_db = round(20.0 * math.log10(max(rms, 1e-6)), 1)
                    self._rms_by_id[input_id] = rms_db
            except asyncio.CancelledError:
                if proc and proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=1.0)
                    except Exception:
                        proc.kill()
                raise
            except (asyncio.IncompleteReadError, Exception):
                if proc and proc.returncode is None:
                    proc.terminate()
                await asyncio.sleep(1.0)

    async def _auto_detect_loop(self) -> None:
        while self._running:
            await asyncio.sleep(0.35)
            # Update cached rms values on AudioInput objects
            for inp in self.inputs:
                db = self._rms_by_id.get(inp.id, -100.0)
                inp.rms_db = db
                inp.signal_present = db >= self.auto_threshold_db

            if self.auto_attach:
                await self._maybe_auto_switch(force=False)

            # Push lightweight meter update to clients
            if self.clients:
                await self._broadcast_json(
                    {
                        "type": "meters",
                        "levels": {
                            i.id: {
                                "rms_db": i.rms_db,
                                "signal_present": i.signal_present,
                            }
                            for i in self.inputs
                        },
                    }
                )

    async def _maybe_auto_switch(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_switch_time) < 1.5:
            return

        current_db = self._rms_by_id.get(self.active_input_id or "", -100.0)
        current_is_monitor = any(
            i.id == self.active_input_id and i.is_monitor for i in self.inputs
        )

        # Find strongest physical input with active signal
        candidates = [
            i
            for i in self.inputs
            if not i.is_monitor and i.source_name and i.availability != "unavailable"
        ]
        if not candidates:
            return

        best = max(candidates, key=lambda i: self._rms_by_id.get(i.id, -100.0))
        best_db = self._rms_by_id.get(best.id, -100.0)

        if best.id == self.active_input_id:
            return

        # Switch if best has signal above threshold and either:
        # - nothing is attached or we're on a monitor
        # - current input has been quiet for >1.2s (or force=True)
        # - best is clearly louder than current (+6 dB)
        quiet_long_enough = (now - self._last_signal_time) >= 1.2 or force or current_is_monitor
        if best_db >= self.auto_threshold_db and (
            not self.active_input_id
            or (quiet_long_enough and best_db > current_db + 5.0)
        ):
            await self.attach_input(
                best.id,
                reason=f"Auto-attached (signal {best_db:.0f} dBFS): {best.label}",
                keep_auto=True,
            )

    async def _broadcast_loop(self) -> None:
        while self._running:
            await asyncio.sleep(1.0 / 30.0)
            if not self.clients:
                continue
            frame = self.dsp.compute_frame(wave_points=768, fft_bins_out=512)
            await self._broadcast_json(frame)

    def get_state_payload(self) -> dict[str, Any]:
        s = self.dsp.settings
        return {
            "type": "state",
            "active_input_id": self.active_input_id,
            "active_source_name": self.active_source_name,
            "auto_attach": self.auto_attach,
            "auto_threshold_db": self.auto_threshold_db,
            "status_reason": self.status_reason,
            "inputs": [i.to_dict() for i in self.inputs],
            "settings": {
                "timebase_ms": s.timebase_ms,
                "trigger_mode": s.trigger_mode,
                "trigger_slope": s.trigger_slope,
                "trigger_level": s.trigger_level,
                "fft_size": s.fft_size,
                "window_type": s.window_type,
                "fft_smoothing": s.fft_smoothing,
                "dc_block": s.dc_block,
                "paused": s.paused,
            },
        }

    async def broadcast_state(self) -> None:
        if self.clients:
            await self._broadcast_json(self.get_state_payload())

    async def _broadcast_json(self, payload: dict) -> None:
        if not self.clients:
            return
        msg = json.dumps(payload, separators=(",", ":"))
        dead: list[web.WebSocketResponse] = []
        for ws in list(self.clients):
            try:
                await ws.send_str(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def handle_client_message(self, data: dict) -> None:
        action = data.get("action")
        if action == "select_input":
            inp_id = data.get("input_id")
            if isinstance(inp_id, str):
                await self.attach_input(inp_id, keep_auto=False)
        elif action == "set_auto_attach":
            await self.set_auto_attach(bool(data.get("enabled", True)))
        elif action == "set_auto_threshold":
            await self.set_auto_threshold(float(data.get("db", -45.0)))
        elif action == "refresh_inputs":
            await self.refresh_inputs(initial=False)
        elif action == "update_settings":
            patch = data.get("settings")
            if isinstance(patch, dict):
                self.dsp.update_settings(patch)
                await self.broadcast_state()
        elif action == "reset_peaks":
            self.dsp.reset_peaks()
