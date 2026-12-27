from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def freq_to_note(freq: float) -> str:
    if freq < 16.0 or freq > 20000.0:
        return "—"
    midi = 69 + 12 * math.log2(freq / 440.0)
    nearest = int(round(midi))
    cents = int(round((midi - nearest) * 100))
    name = NOTE_NAMES[nearest % 12]
    octave = (nearest // 12) - 1
    sign = "+" if cents >= 0 else ""
    return f"{name}{octave} ({sign}{cents}c)"


@dataclass
class ScopeSettings:
    sample_rate: int = 48000
    timebase_ms: float = 20.0  # total horizontal span in ms (10 divisions)
    trigger_mode: str = "auto"  # "auto" | "normal" | "free"
    trigger_slope: str = "rising"  # "rising" | "falling"
    trigger_level: float = 0.0
    fft_size: int = 4096  # 1024 | 2048 | 4096 | 8192
    window_type: str = "hann"  # "hann" | "hamming" | "blackman" | "flattop" | "rect"
    fft_smoothing: float = 0.45  # 0.0 .. 0.9
    dc_block: bool = True
    paused: bool = False


class ScopeDSP:
    def __init__(self, sample_rate: int = 48000) -> None:
        self.sample_rate = sample_rate
        self.settings = ScopeSettings(sample_rate=sample_rate)
        # Keep 1.5 seconds of history (enough for 500ms timebase + trigger search)
        self._buf_len = int(sample_rate * 1.5)
        self._ring = np.zeros(self._buf_len, dtype=np.float32)
        self._write_pos = 0
        self._total_written = 0

        self._window_cache: dict[tuple[str, int], np.ndarray] = {}
        self._smooth_fft: np.ndarray | None = None
        self._peak_fft: np.ndarray | None = None
        self._last_triggered_wave: list[float] | None = None

    def reset_peaks(self) -> None:
        self._peak_fft = None

    def reset_buffer(self) -> None:
        self._ring.fill(0.0)
        self._write_pos = 0
        self._total_written = 0
        self._smooth_fft = None
        self._peak_fft = None
        self._last_triggered_wave = None

    def update_settings(self, patch: dict) -> None:
        s = self.settings
        if "timebase_ms" in patch:
            s.timebase_ms = float(np.clip(float(patch["timebase_ms"]), 2.0, 500.0))
        if "trigger_mode" in patch and patch["trigger_mode"] in ("auto", "normal", "free"):
            s.trigger_mode = patch["trigger_mode"]
        if "trigger_slope" in patch and patch["trigger_slope"] in ("rising", "falling"):
            s.trigger_slope = patch["trigger_slope"]
        if "trigger_level" in patch:
            s.trigger_level = float(np.clip(float(patch["trigger_level"]), -1.0, 1.0))
        if "fft_size" in patch:
            val = int(patch["fft_size"])
            if val in (1024, 2048, 4096, 8192):
                if val != s.fft_size:
                    s.fft_size = val
                    self._smooth_fft = None
                    self._peak_fft = None
        if "window_type" in patch and patch["window_type"] in (
            "hann",
            "hamming",
            "blackman",
            "flattop",
            "rect",
        ):
            s.window_type = patch["window_type"]
        if "fft_smoothing" in patch:
            s.fft_smoothing = float(np.clip(float(patch["fft_smoothing"]), 0.0, 0.92))
        if "dc_block" in patch:
            s.dc_block = bool(patch["dc_block"])
        if "paused" in patch:
            s.paused = bool(patch["paused"])

    def push_samples(self, samples: np.ndarray) -> None:
        if self.settings.paused or samples.size == 0:
            return
        n = samples.size
        if n >= self._buf_len:
            self._ring[:] = samples[-self._buf_len :]
            self._write_pos = 0
            self._total_written += n
            return

        end = self._write_pos + n
        if end <= self._buf_len:
            self._ring[self._write_pos : end] = samples
        else:
            first = self._buf_len - self._write_pos
            self._ring[self._write_pos :] = samples[:first]
            self._ring[: n - first] = samples[first:]
        self._write_pos = end % self._buf_len
        self._total_written += n

    def _latest(self, count: int) -> np.ndarray:
        count = min(count, self._buf_len)
        start = (self._write_pos - count) % self._buf_len
        if start + count <= self._buf_len:
            return self._ring[start : start + count].copy()
        first = self._buf_len - start
        out = np.empty(count, dtype=np.float32)
        out[:first] = self._ring[start:]
        out[first:] = self._ring[: count - first]
        return out

    def _get_window(self, kind: str, n: int) -> np.ndarray:
        key = (kind, n)
        w = self._window_cache.get(key)
        if w is not None:
            return w
        if kind == "hann":
            w = np.hanning(n)
        elif kind == "hamming":
            w = np.hamming(n)
        elif kind == "blackman":
            w = np.blackman(n)
        elif kind == "flattop":
            idx = np.arange(n, dtype=np.float64)
            t = 2.0 * np.pi * idx / (n - 1)
            w = (
                0.21557895
                - 0.41663158 * np.cos(t)
                + 0.277263158 * np.cos(2 * t)
                - 0.083578947 * np.cos(3 * t)
                + 0.006947368 * np.cos(4 * t)
            )
        else:
            w = np.ones(n, dtype=np.float64)
        w = w.astype(np.float32)
        self._window_cache[key] = w
        return w

    def compute_frame(self, wave_points: int = 768, fft_bins_out: int = 512) -> dict:
        s = self.settings
        sr = self.sample_rate

        # 1) Oscilloscope trace with edge triggering
        span_samples = max(64, int(round(sr * (s.timebase_ms / 1000.0))))
        # Grab extra lookback so we can align a trigger edge near the left (10% pre-trigger)
        pre_trigger = max(8, span_samples // 10)
        search_len = min(span_samples * 2, self._buf_len - span_samples - 16)
        raw_len = min(self._buf_len, span_samples + max(search_len, pre_trigger + 32))
        buf = self._latest(raw_len)

        if s.dc_block and buf.size > 0:
            buf = buf - float(np.mean(buf))

        triggered = False
        start_idx = max(0, buf.size - span_samples)

        if s.trigger_mode != "free" and buf.size >= span_samples + pre_trigger + 4:
            lvl = s.trigger_level
            # Search backwards from the latest valid window so trace stays fresh
            search_start = pre_trigger + 1
            search_end = buf.size - (span_samples - pre_trigger)
            if search_end > search_start:
                seg_prev = buf[search_start - 1 : search_end - 1]
                seg_curr = buf[search_start:search_end]
                hyst = 0.004
                if s.trigger_slope == "rising":
                    crossings = np.flatnonzero((seg_prev < lvl - hyst) & (seg_curr >= lvl))
                else:
                    crossings = np.flatnonzero((seg_prev > lvl + hyst) & (seg_curr <= lvl))
                if crossings.size > 0:
                    trig_pos = search_start + int(crossings[-1])
                    start_idx = trig_pos - pre_trigger
                    triggered = True

        if triggered or s.trigger_mode != "normal" or self._last_triggered_wave is None:
            segment = buf[start_idx : start_idx + span_samples]
            if segment.size < span_samples:
                segment = np.pad(segment, (0, span_samples - segment.size))
            # Resample segment to `wave_points`
            if segment.size == wave_points:
                wave = segment
            elif segment.size > wave_points * 2:
                # Min/max envelope decimation would distort sine waves at medium zoom; linear interp is crisp
                x_old = np.linspace(0.0, 1.0, segment.size, dtype=np.float32)
                x_new = np.linspace(0.0, 1.0, wave_points, dtype=np.float32)
                wave = np.interp(x_new, x_old, segment)
            else:
                x_old = np.linspace(0.0, 1.0, segment.size, dtype=np.float32)
                x_new = np.linspace(0.0, 1.0, wave_points, dtype=np.float32)
                wave = np.interp(x_new, x_old, segment)
            wave_list = [round(float(v), 5) for v in wave]
            if triggered or s.trigger_mode != "normal":
                self._last_triggered_wave = wave_list
        else:
            wave_list = self._last_triggered_wave

        # 2) Measurements on the latest 50ms slice
        meas_n = min(buf.size, int(sr * 0.05))
        meas_seg = buf[-meas_n:] if meas_n > 0 else buf
        if meas_seg.size > 0:
            rms = float(np.sqrt(np.mean(meas_seg * meas_seg)))
            peak = float(np.max(np.abs(meas_seg)))
            vpp = float(np.max(meas_seg) - np.min(meas_seg))
        else:
            rms = 0.0
            peak = 0.0
            vpp = 0.0
        rms_db = 20.0 * math.log10(max(rms, 1e-6))
        peak_db = 20.0 * math.log10(max(peak, 1e-6))
        clipping = peak >= 0.985

        # 3) FFT Spectrum
        n_fft = s.fft_size
        fft_in = self._latest(n_fft)
        if fft_in.size < n_fft:
            fft_in = np.pad(fft_in, (n_fft - fft_in.size, 0))
        if s.dc_block:
            fft_in = fft_in - float(np.mean(fft_in))

        win = self._get_window(s.window_type, n_fft)
        coherent_gain = float(np.sum(win)) / 2.0  # rfft single-sided amplitude scaling
        spec = np.fft.rfft(fft_in * win)
        mag = np.abs(spec) / max(coherent_gain, 1e-9)
        mag_db = 20.0 * np.log10(np.maximum(mag, 1e-6)).astype(np.float32)
        mag_db = np.clip(mag_db, -120.0, 6.0)

        # Exponential smoothing
        alpha = 1.0 - s.fft_smoothing
        if self._smooth_fft is None or self._smooth_fft.size != mag_db.size:
            self._smooth_fft = mag_db.copy()
        else:
            self._smooth_fft = (alpha * mag_db + (1.0 - alpha) * self._smooth_fft).astype(
                np.float32
            )

        # Peak hold
        if self._peak_fft is None or self._peak_fft.size != self._smooth_fft.size:
            self._peak_fft = self._smooth_fft.copy()
        else:
            self._peak_fft = np.maximum(self._peak_fft, self._smooth_fft)

        # Dominant frequency (skip DC bins < 18 Hz)
        bin_hz = sr / n_fft
        min_bin = max(1, int(math.ceil(18.0 / bin_hz)))
        if self._smooth_fft.size > min_bin + 2:
            sub = self._smooth_fft[min_bin:]
            rel_idx = int(np.argmax(sub))
            pk_bin = min_bin + rel_idx
            pk_db = float(self._smooth_fft[pk_bin])

            # Parabolic interpolation around peak bin for sub-Hz precision
            if 1 <= pk_bin < self._smooth_fft.size - 1 and pk_db > -80.0:
                y0 = float(self._smooth_fft[pk_bin - 1])
                y1 = float(self._smooth_fft[pk_bin])
                y2 = float(self._smooth_fft[pk_bin + 1])
                denom = y0 - 2.0 * y1 + y2
                delta = 0.5 * (y0 - y2) / denom if abs(denom) > 1e-9 else 0.0
                delta = max(-0.5, min(0.5, delta))
                dom_freq = (pk_bin + delta) * bin_hz
            else:
                dom_freq = pk_bin * bin_hz if pk_db > -80.0 else 0.0
        else:
            dom_freq = 0.0
            pk_db = -120.0

        # Downsample FFT bins for transport while preserving peaks (max-pooling)
        total_bins = self._smooth_fft.size
        if total_bins > fft_bins_out:
            edges = np.linspace(0, total_bins, fft_bins_out + 1, dtype=int)
            fft_out = [
                round(float(np.max(self._smooth_fft[edges[i] : max(edges[i] + 1, edges[i + 1])])), 2)
                for i in range(fft_bins_out)
            ]
            peak_out = [
                round(float(np.max(self._peak_fft[edges[i] : max(edges[i] + 1, edges[i + 1])])), 2)
                for i in range(fft_bins_out)
            ]
        else:
            fft_out = [round(float(v), 2) for v in self._smooth_fft]
            peak_out = [round(float(v), 2) for v in self._peak_fft]

        return {
            "type": "frame",
            "sample_rate": sr,
            "timebase_ms": s.timebase_ms,
            "nyquist_hz": sr / 2.0,
            "fft_size": n_fft,
            "triggered": triggered,
            "waveform": wave_list,
            "fft_db": fft_out,
            "fft_peak_db": peak_out,
            "metrics": {
                "rms_db": round(rms_db, 1),
                "peak_db": round(peak_db, 1),
                "vpp": round(vpp, 4),
                "dominant_freq": round(dom_freq, 1),
                "dominant_note": freq_to_note(dom_freq) if dom_freq >= 18.0 and pk_db > -70.0 else "—",
                "dominant_db": round(pk_db, 1),
                "clipping": clipping,
            },
        }
