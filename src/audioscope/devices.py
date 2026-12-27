from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import asdict, dataclass, field
from typing import Awaitable, Callable


@dataclass
class AudioInput:
    id: str
    label: str
    sublabel: str
    group: str
    card_name: str
    port_name: str | None
    source_name: str | None
    availability: str  # "available" | "unknown" | "unavailable"
    is_monitor: bool = False
    is_active_port: bool = False
    profiles: list[str] = field(default_factory=list)
    active_profile: str = "off"
    sample_rate: int = 48000
    channels: int = 1
    rms_db: float = -100.0
    signal_present: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _run_pactl_json(*args: str) -> list[dict]:
    try:
        out = subprocess.check_output(
            ["pactl", "-f", "json", *args],
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
        return json.loads(out.decode("utf-8"))
    except Exception:
        return []


def _classify_card(card: dict) -> tuple[str, str]:
    props = card.get("properties", {})
    bus = props.get("device.bus", "")
    desc = (
        props.get("device.description")
        or props.get("alsa.card_name")
        or card.get("name", "Audio Card")
    )
    low = f"{desc} {card.get('name', '')}".lower()

    if "h888" in low or "wireless" in low or "2.4" in low:
        return "Wireless 2.4GHz", desc
    if bus == "usb" or "usb" in low:
        return "USB Audio", desc
    if bus == "pci" or "hd-audio" in low or "starship" in low or "hda" in low:
        return "Motherboard Analog", desc
    return "Other Input", desc


def _normalize_availability(raw: str | None) -> str:
    if not raw:
        return "unknown"
    r = raw.lower()
    if r == "available":
        return "available"
    if "not available" in r:
        return "unavailable"
    return "unknown"


def _is_input_port(port_name: str, port_data: dict) -> bool:
    low = port_name.lower()
    if "output" in low or "hdmi" in low or "spdif" in low or "iec958" in low:
        return False
    if "input" in low or "mic" in low or "linein" in low or "line-in" in low:
        return True
    ptype = (port_data.get("type") or "").lower()
    return ptype in ("mic", "headset")


def _friendly_port_label(card_desc: str, group: str, port_name: str, port_desc: str) -> tuple[str, str]:
    low_port = port_name.lower()
    if group == "Motherboard Analog":
        if "linein" in low_port or "line-in" in low_port:
            return "Mobo Line In", card_desc
        if "rear-mic" in low_port:
            return "Mobo Rear Mic", card_desc
        if "front-mic" in low_port:
            return "Mobo Front Mic", card_desc
        return f"Mobo {port_desc}", card_desc
    if "ab13x" in card_desc.lower():
        return "USB 3.5mm Combo (AB13X)", f"{port_desc} · {card_desc}"
    if "h888" in card_desc.lower():
        return "H888 2.4GHz Receiver", f"{port_desc} · {card_desc}"
    return f"{card_desc}", port_desc


def discover_inputs() -> list[AudioInput]:
    cards = _run_pactl_json("list", "cards")
    sources = _run_pactl_json("list", "sources")

    # Map card_name -> non-monitor sources belonging to it
    sources_by_card: dict[str, list[dict]] = {}
    monitor_sources: list[dict] = []
    orphan_input_sources: list[dict] = []

    card_names = {c.get("name") for c in cards}

    for src in sources:
        if src.get("monitor_source"):
            monitor_sources.append(src)
            continue
        props = src.get("properties", {})
        cname = props.get("device.name") or ""
        if cname in card_names:
            sources_by_card.setdefault(cname, []).append(src)
        else:
            # Match by alsa.card if device.name wasn't populated
            matched = False
            alsa_card = props.get("alsa.card")
            if alsa_card is not None:
                for c in cards:
                    if c.get("properties", {}).get("alsa.card") == alsa_card:
                        sources_by_card.setdefault(c["name"], []).append(src)
                        matched = True
                        break
            if not matched:
                orphan_input_sources.append(src)

    inputs: list[AudioInput] = []

    for card in cards:
        cname = card.get("name", "")
        group, card_desc = _classify_card(card)
        active_profile = card.get("active_profile") or "off"
        ports = card.get("ports") or {}
        if isinstance(ports, list):
            ports = {p.get("name", f"port-{i}"): p for i, p in enumerate(ports)}

        card_sources = sources_by_card.get(cname, [])
        primary_source = card_sources[0] if card_sources else None

        input_ports = [
            (pname, pdata)
            for pname, pdata in ports.items()
            if _is_input_port(pname, pdata)
        ]

        if not input_ports:
            # No input ports on this card (e.g., GPU HDMI-only card)
            continue

        for pname, pdata in input_ports:
            port_desc = pdata.get("description") or pname
            label, sublabel = _friendly_port_label(card_desc, group, pname, port_desc)
            avail = _normalize_availability(pdata.get("availability"))
            profiles = list(pdata.get("profiles") or [])

            # Find matching active source (if card profile exposes an input source)
            matched_source = None
            is_active_port = False
            for s in card_sources:
                s_ports = [sp.get("name") for sp in (s.get("ports") or [])]
                if not s_ports or pname in s_ports:
                    matched_source = s
                    is_active_port = s.get("active_port") == pname or len(input_ports) == 1
                    break
            if matched_source is None and primary_source is not None:
                matched_source = primary_source
                is_active_port = matched_source.get("active_port") == pname

            inputs.append(
                AudioInput(
                    id=f"{cname}::{pname}",
                    label=label,
                    sublabel=sublabel,
                    group=group,
                    card_name=cname,
                    port_name=pname,
                    source_name=matched_source["name"] if matched_source else None,
                    availability=avail,
                    is_monitor=False,
                    is_active_port=is_active_port,
                    profiles=profiles,
                    active_profile=active_profile,
                )
            )

    # Any virtual / non-card physical input sources
    for src in orphan_input_sources:
        inputs.append(
            AudioInput(
                id=f"source::{src['name']}",
                label=src.get("description") or src["name"],
                sublabel=src.get("driver") or "PipeWire",
                group="Virtual Input",
                card_name="",
                port_name=src.get("active_port"),
                source_name=src["name"],
                availability="available",
                is_monitor=False,
                is_active_port=True,
                active_profile="active",
            )
        )

    # Monitor (loopback) sources for testing / scoping system playback
    for src in monitor_sources:
        state = (src.get("state") or "").upper()
        inputs.append(
            AudioInput(
                id=f"monitor::{src['name']}",
                label=src.get("description") or src["name"],
                sublabel=f"Loopback · {state}",
                group="System Monitor",
                card_name="",
                port_name=src.get("active_port"),
                source_name=src["name"],
                availability="available" if state == "RUNNING" else "unknown",
                is_monitor=True,
                is_active_port=True,
                active_profile="monitor",
            )
        )

    # Sort: physical inputs first (plugged/ready before unplugged), then monitors
    group_order = {
        "USB Audio": 0,
        "Wireless 2.4GHz": 1,
        "Motherboard Analog": 2,
        "Other Input": 3,
        "Virtual Input": 4,
        "System Monitor": 5,
    }
    avail_order = {"available": 0, "unknown": 1, "unavailable": 2}
    inputs.sort(
        key=lambda x: (
            1 if x.is_monitor else 0,
            avail_order.get(x.availability, 9),
            group_order.get(x.group, 9),
            x.label.lower(),
        )
    )
    return inputs


def _pick_best_profile(inp: AudioInput) -> str | None:
    if not inp.profiles:
        return None
    # Prefer duplex analog if present so we don't kill playback on the same card
    for preferred in (
        "output:analog-stereo+input:analog-stereo",
        "output:analog-stereo+input:mono-fallback",
        "input:analog-stereo",
        "input:mono-fallback",
    ):
        if preferred in inp.profiles:
            return preferred
    # Fallback to first profile mentioning input
    for prof in inp.profiles:
        if "input" in prof:
            return prof
    return inp.profiles[0]


async def activate_input(inp: AudioInput) -> str | None:
    """Ensure the card profile and port for `inp` are active, returning the PipeWire source name."""
    if inp.is_monitor or not inp.card_name:
        return inp.source_name

    source_name = inp.source_name

    # If no active source yet (e.g. Motherboard HD-Audio card is currently 'off'), activate an input profile
    if not source_name:
        profile = _pick_best_profile(inp)
        if profile:
            proc = await asyncio.create_subprocess_exec(
                "pactl",
                "set-card-profile",
                inp.card_name,
                profile,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
            await asyncio.sleep(0.2)
            # Re-discover to find the newly created source name
            refreshed = await asyncio.to_thread(discover_inputs)
            for item in refreshed:
                if item.id == inp.id and item.source_name:
                    source_name = item.source_name
                    break

    if not source_name:
        return None

    # Switch port if needed (e.g. Rear Mic -> Line In on Motherboard)
    if inp.port_name:
        proc = await asyncio.create_subprocess_exec(
            "pactl",
            "set-source-port",
            source_name,
            inp.port_name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.wait()
        # Ensure unmuted
        proc2 = await asyncio.create_subprocess_exec(
            "pactl",
            "set-source-mute",
            source_name,
            "0",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc2.wait()

    return source_name


async def watch_pactl_events(on_change: Callable[[str], Awaitable[None]]) -> None:
    """Subscribe to PipeWire/PulseAudio device/card/source changes for instant hot-plug & jack-detect."""
    while True:
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "pactl",
                "subscribe",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="ignore").strip()
                if " on card " in text or " on source " in text:
                    await on_change(text)
        except asyncio.CancelledError:
            if proc and proc.returncode is None:
                proc.terminate()
            raise
        except Exception:
            await asyncio.sleep(1.5)
        finally:
            if proc and proc.returncode is None:
                try:
                    proc.terminate()
                    await proc.wait()
                except Exception:
                    pass
