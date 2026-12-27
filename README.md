# AudioScope

A lightweight, real-time **Oscilloscope & FFT Spectrum Analyzer** for Linux (PipeWire / PulseAudio) with automatic input detection, jack-plug auto-attach, and live multi-input level monitoring.

![AudioScope UI](docs/screenshot.png)

## Features

- **Auto-Detect & Auto-Attach**: Watches PipeWire/PulseAudio (`pactl subscribe`) for newly plugged 3.5mm jacks or USB/wireless audio receivers, and scans live signal levels across all active inputs to automatically attach to the active source.
- **Auto-Activates Motherboard Ports**: Automatically activates disabled card profiles and switches ports (e.g. Line In, Rear Mic, Front Mic) when selected or plugged in.
- **Oscilloscope (Time Domain)**: Adjustable timebase (`5 ms` – `500 ms`), vertical gain (`0.5×` – `16×` or `Auto`), edge trigger (`Auto` / `Normal` / `Free`), rising/falling slope, trigger level, DC block, and `RUN` / `HOLD`.
- **FFT Spectrum Analyzer**: `1024` – `8192` point FFT, selectable window (`Hann`, `Hamming`, `Blackman`, `Flat-top`, `Rect`), Log/Linear frequency scale (`20 Hz – 24 kHz`), smoothing, peak hold, and dominant frequency + musical note readout.
- **System Loopback Monitors**: Optional collapsible list of system monitor sources for scoping playback audio.

## Requirements

- Linux with PipeWire or PulseAudio (`pactl` and `parec`)
- Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)

## Quick Start

```bash
git clone https://github.com/DodoBird-debian/audioscope.git
cd audioscope
./run.sh
```

Or run manually without auto-opening a browser:

```bash
uv run audioscope --host 127.0.0.1 --port 8765
```

Then open `http://127.0.0.1:8765` in your browser.

## License

[MIT](LICENSE)
