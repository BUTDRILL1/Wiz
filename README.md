# WiZ Studio (`wiz-studio`)

[![PyPI version](https://img.shields.io/pypi/v/wiz-studio.svg)](https://pypi.org/project/wiz-studio/)
[![Python](https://img.shields.io/pypi/pyversions/wiz-studio.svg)](https://pypi.org/project/wiz-studio/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Cross-platform dark-glass desktop studio and CLI for controlling any **WiZ Wi-Fi smart bulb** over local UDP (`38899`)—featuring ultra-low latency music sync, beat-predictive blackout strobe, bezel-weighted screen ambilight, Valorant HUD telemetry, and live LED color calibration.

---

## Hardware & OS Compatibility

Works with **any WiZ Wi-Fi smart bulb** on your local network (no hardcoded IPs, MACs, or model locks):
- **RGB / RGBW / RGBWW bulbs:** Full support across all modes (`Controls`, `Music Sync`, `Screen Match`, `Valorant`, `Calibration`).
- **Tunable-white / dimmable-only bulbs:** Power, Brightness (`0–100%`), and White Temperature (`2200–6500K`) work; RGB sync modes are ignored by non-RGB hardware.
- **Operating Systems:**
  - **Windows 10 / 11** (`x64` WASAPI loopback via `PyAudioWPatch`, `ARM64` via `sounddevice`).
  - **Linux** (Arch, Fedora, Ubuntu, Debian, Mint, openSUSE, etc. — 12 ms PipeWire/PulseAudio `parec` audio; X11/XWayland for `Screen Match` & `Valorant`).
  - **macOS** (Apple Silicon & Intel `universal2`).

---

## Key Features

- **Multi-Interface Auto-Discovery (`discover_wiz.py`):** Binds `SO_BROADCAST` UDP sockets on every local IPv4 interface to send parallel `getPilot` bursts—discovers bulbs in ~1s even when VPNs, Tailscale, Docker, or WSL2 virtual adapters are active.
- **Music Beat Sync & Proportional Blackout Strobe (`Music Sync`):**
  - **3-Band MAD Onset Detector (`wiz_onset.py`):** Log-compressed spectral flux (`2048`-sample Hanning FFT at `48 kHz`) with median/MAD z-scoring across `kick` (40–160 Hz), `snare` (180–2500 Hz), and `hat` (4500–12000 Hz).
  - **Beat-Grid Tempo Predictor (`wiz_tempo.py`):** Phase-locks onto 75–175 BPM kick intervals with a **40 ms predictive lead** to offset Wi-Fi and bulb latency.
  - **Proportional Blackout Strobe (`wiz_strobe.py`):** Band-mapped club palettes, hit-strength-scaled flash duration & dimming, automatic bulb capability probing (`getUserConfig` `fadeIn`/`fadeOut` for `zero_fade`, `getModelConfig` `minDimLevel`), and instant blackout on pause/silence (~160 ms).
  - **Non-Blocking Audio Engine (`wiz_music_sync.py`):** Drains audio non-blockingly (`parec` on Linux, WASAPI loopback on Windows, deque stream on `sounddevice`), trims stale backlog > 4 hops, and renders 6 themes (`Rainbow`, `Club`, `Strobe`, `Fire`, `Ocean`, `Sesh`) alongside a 30 FPS waveform & 3-band VU visualizer.
- **Screen Ambilight (`Screen Match`):** Full-screen and bezel-weighted edge zones (`Top Left`, `Top Center`, `Top Right`, `Left Edge`, `Right Edge`) via `mss`.
- **Shared Sync Rate Knob:** Live **`4–100 FPS`** (`250–10 ms`) rate slider synchronized across Music Sync and Screen Match.
- **LED Color Calibration & RGBW Mapping (`Calibration`):** Live toggle & sliders for Gamma (`2.20`), R/G/B channel gains (`100% / 82% / 88%`), RGBW White Blend (`65%`), and Cool/Warm White Balance (`50%`) applied across GUI, CLI, Screen Match, and Music Sync.
- **Valorant Telemetry (`Valorant`):** 12 agent profiles, low-HP glow, damage vignette flash, minimap motion scanner, elimination gold flash, and 45s accelerating spike countdown strobe.
- **Native OS App Launcher (`wiz_app_shortcut.py`):** Automatically registers **WiZ Studio** in Windows Start Menu, macOS `~/Applications`, or Linux XDG application menus on first run (or via `wiz-install-app`), plus system tray background mode.

---

## Installation

### Recommended: Install via `pipx`

`pipx` installs **`wiz-studio`** into its own isolated virtual environment and exposes all 4 commands (`wiz-gui`, `wiz-control`, `wiz-discover`, `wiz-install-app`) globally on your `PATH` without touching system Python.

#### 1. OS Prerequisites
- **Windows 10 / 11:**
  ```powershell
  python -m pip install --user pipx
  python -m pipx ensurepath
  ```
  *(All GUI, screen, and WASAPI audio libraries install automatically from prebuilt wheels—no compiler or external SDK required.)*
- **Arch Linux:**
  ```bash
  sudo pacman -S python-pipx pipewire-pulse portaudio
  pipx ensurepath
  ```
- **Fedora:**
  ```bash
  sudo dnf install pipx pipewire-pulseaudio portaudio
  pipx ensurepath
  ```
- **Ubuntu / Debian / Mint:**
  ```bash
  sudo apt install pipx pulseaudio-utils libportaudio2
  pipx ensurepath
  ```
- **macOS (Apple Silicon & Intel):**
  ```bash
  brew install pipx
  pipx ensurepath
  # Optional for system audio loopback capture:
  brew install --cask background-music
  ```
  *(Grant **Screen Recording** permission to your terminal/app in `System Settings → Privacy & Security` to use `Screen Match` or `Valorant`.)*

#### 2. Install `wiz-studio`
From **PyPI**:
```bash
pipx install wiz-studio
```

Or directly from **GitHub** (latest `main`):
```bash
pipx install git+https://github.com/BUTDRILL1/Wiz.git
```

### Local Development Setup (`.venv`)

```bash
git clone https://github.com/BUTDRILL1/Wiz.git
cd Wiz
python -m venv .venv

# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -e .
```

---

## Usage

### 1. Launch the Desktop Studio (`wiz-gui`)
```bash
# Auto-discovers your WiZ bulb in ~1s and registers the OS app-menu shortcut
wiz-gui

# Or connect to a specific bulb IP directly
wiz-gui 192.168.1.7
```

### 2. OS App Menu / Start Menu Shortcut (`wiz-install-app`)
Running `wiz-gui` once registers **WiZ Studio** automatically, or manage the launcher manually:
```bash
wiz-install-app              # Install / refresh OS app-menu shortcut & icon
wiz-install-app --uninstall  # Remove OS app-menu shortcut & icon
```
| OS | Installed Launcher Location |
| :--- | :--- |
| **Linux (all XDG distros)** | `~/.local/share/applications/wiz-studio.desktop` + icons in `~/.local/share/icons/hicolor/` |
| **Windows 10 / 11** | `%APPDATA%\Microsoft\Windows\Start Menu\Programs\WiZ Studio.lnk` + `.ico` in `%LOCALAPPDATA%\wiz-studio\` |
| **macOS** | `~/Applications/WiZ Studio.app` (`Info.plist`, `.icns`, launcher) |

### 3. Discover Bulbs on LAN (`wiz-discover`)
```bash
wiz-discover
```

### 4. Command-Line Control (`wiz-control`)
```bash
# Power ON / OFF
wiz-control 192.168.1.7 on
wiz-control 192.168.1.7 off

# Read current bulb state (Power, Brightness %, Color Temp K, RGB)
wiz-control 192.168.1.7 state

# Brightness (0-100%)
wiz-control 192.168.1.7 brightness 65

# White Temperature (2200-6500K) + optional brightness (default 100)
wiz-control 192.168.1.7 temperature 3000 80

# Calibrated RGB (0-255 each) + optional brightness (default 100)
wiz-control 192.168.1.7 rgb 255 128 0 90
```

---

## Uninstallation

Remove the OS launcher shortcut first, then uninstall the package:
```bash
wiz-install-app --uninstall
pipx uninstall wiz-studio
```

---

## LED Color Calibration (`Calibration` Page)

Raw sRGB sent directly to WiZ LEDs looks washed-out or green-shifted because LED PWM is nearly linear while sRGB is gamma-encoded (`~2.2`). [`wiz_color.py`](wiz_color.py) calibrates all RGB output in real time:

| Parameter | Default | Range | Effect |
| :--- | :---: | :---: | :--- |
| **Gamma** | `2.20` | `1.00–3.00` | Linearizes sRGB so mid-tones (orange, amber, pink) match screen perception. |
| **Red / Green / Blue Channel** | `100% / 82% / 88%` | `40%–120%` | Balances WiZ's stronger green/blue emitters against red. |
| **RGBW White Blend** | `65%` | `0%–100%` | Extracts shared RGB floor into dedicated Cool (`c`) / Warm (`w`) white LEDs for clean whites & pastels. |
| **White Balance** | `50%` | `0%–100%` | Crossfades extracted white between Cool (`c`) and Warm (`w`) LEDs. |

---

## Architecture

| File | Description |
| :--- | :--- |
| [`wiz_gui.py`](wiz_gui.py) | Dark-glass PySide6 studio (`PySide6-Essentials`), sidebar navigation, async worker, and system tray. |
| [`wiz_music_sync.py`](wiz_music_sync.py) | Non-blocking audio capture (WASAPI / `parec` / `sounddevice`), backlog trim, silence gate, and theme renderer. |
| [`wiz_onset.py`](wiz_onset.py) | 3-band (`kick` / `snare` / `hat`) spectral flux + median/MAD onset detector. |
| [`wiz_tempo.py`](wiz_tempo.py) | 75–175 BPM beat-grid tracker with 40 ms predictive lead. |
| [`wiz_strobe.py`](wiz_strobe.py) | Proportional blackout strobe controller & band-mapped club palettes. |
| [`wiz_screen_sync.py`](wiz_screen_sync.py) | `mss` screen ambilight engine with bezel-proximity spatial weighting. |
| [`wiz_color.py`](wiz_color.py) | Perceptual gamma, channel gain, and RGB → RGBWW calibration engine. |
| [`discover_wiz.py`](discover_wiz.py) | Multi-interface parallel UDP `getPilot` broadcast scanner + `pywizlight` fallback (`wiz-discover`). |
| [`wiz_control.py`](wiz_control.py) | CLI controller for power, brightness, color temperature, RGB, and state (`wiz-control`). |
| [`wiz_app_shortcut.py`](wiz_app_shortcut.py) | Zero-dependency OS launcher & icon installer for Linux, Windows, and macOS (`wiz-install-app`). |
| [`wiz_alerts.py`](wiz_alerts.py) | Non-destructive UDP notification flash bursts with state restoration. |
| [`wiz_valorant.py`](wiz_valorant.py) | Real-time Valorant HUD color and game-event lighting engine. |

---

## Troubleshooting

- **Autoscan finds no bulbs:** Confirm laptop and bulb are on the same 2.4/5 GHz LAN (client isolation disabled) and local UDP port `38899` is open. You can always pass the IP directly (`wiz-gui 192.168.x.x`).
- **Linux Music Sync has no audio:** Ensure `pipewire-pulse` (or `pulseaudio-utils`) is installed so `parec` and `pactl` are available on `PATH`.
- **Linux Screen Match on Wayland:** `mss` captures X11 (`XDG_SESSION_TYPE=x11`); switch to an X11 session if your Wayland compositor blocks root-window capture.
- **macOS Screen Match is black:** Enable **Screen Recording** for your terminal/app under `System Settings → Privacy & Security`.

---

## Credits & License

Developed and packaged by **Amil** ([@BUTDRILL1](https://github.com/BUTDRILL1)). Released under the [MIT License](LICENSE).
