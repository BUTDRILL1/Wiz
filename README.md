# Wiz Bulb Controller for Laptop

This project allows you to control your Wiz LED bulb from your laptop using Python scripts.

## Files Included

1. `discover_wiz.py` - Discovers Wiz bulbs on your network
2. `wiz_control.py` - Command-line interface for controlling your bulb
3. `wiz_gui.py` - Graphical user interface for controlling your bulb

## Setup

1. **Install Python** (if not already installed)
2. **Install required library**:
   ```bash
   pip install pywizlight
   ```

## Usage

### 1. Discover Your Bulb
First, find your bulb's IP address:
```bash
python discover_wiz.py
```
This will scan your network and show you any Wiz bulbs found.

### 2. Command Line Control
Once you know your bulb's IP (e.g., 192.168.1.10), you can control it via command line:

```bash
# Turn on/off
python wiz_control.py 192.168.1.10 on
python wiz_control.py 192.168.1.10 off

# Set brightness (0-100)
python wiz_control.py 192.168.1.10 brightness 50

# Set color temperature (2200-6500K) and brightness
python wiz_control.py 192.168.1.10 temperature 3000 80

# Set RGB color (0-255 each) and brightness
python wiz_control.py 192.168.1.10 rgb 255 100 50

# Get current state
python wiz_control.py 192.168.1.10 state
```

### 3. Graphical User Interface (WiZ CyberStudio Pro)
Launch directly without arguments (it will automatically scan your network for WiZ bulbs):
```bash
python wiz_gui.py
```
Or specify an IP directly:
```bash
python wiz_gui.py 192.168.1.10
```

## Features

- **In-App Auto Discovery & Device Switcher** (Scan & switch bulbs seamlessly)
- **Live Audio VU Equalizer & Beat Strobe** (WASAPI loopback & microphone reactive sync)
- **Screen Ambilight Spatial Matching** (Perimeter edge & full-screen screen sync)
- **Custom Scene Presets** (Save & apply custom lighting profiles)
- **System Tray Integration** (Run in background with quick actions)
- **Notification Flash Alert Overlay** (Fast UDP flash alerts with state restoration)
- **On/Off, Brightness, Color Temperature, & 2D HSV Spectrum Controls**

## Cross-Platform Setup

### Windows
```bash
pip install PySide6 pywizlight pyaudiowpatch sounddevice mss numpy Pillow
```

### macOS (Apple Silicon M1/M2/M3/M4 & Intel)
1. Install Python dependencies:
   ```bash
   pip install PySide6 pywizlight sounddevice mss numpy Pillow
   ```
2. (Optional) For automatic system audio capture with AirPods/Speakers:
   ```bash
   brew install --cask background-music
   ```
3. Grant **Screen Recording** permission to Terminal in `System Settings -> Privacy & Security`.

## Usage

### 1. Launch GUI Studio (WiZ CyberStudio Pro)
Launch directly without arguments (automatically scans and connects to your bulb in ~1s):
```bash
python wiz_gui.py
```
Or specify an IP directly:
```bash
python wiz_gui.py 192.168.1.7
```

### 2. Command Line Control
```bash
# Power
python wiz_control.py 192.168.1.7 on
python wiz_control.py 192.168.1.7 off

# Brightness (0-100)
python wiz_control.py 192.168.1.7 brightness 50

# White Temperature (2200-6500K)
python wiz_control.py 192.168.1.7 temperature 3000 80

# RGB Color
python wiz_control.py 192.168.1.7 rgb 255 100 50
```

## Features

- **In-App Auto Discovery**: Fast 1-second dynamic subnet detection.
- **Audio Soundwave & Spectrum Visualizer**: 60 FPS real-time oscilloscope wave and 3-band VU equalizer.
- **Screen Ambilight Spatial Matching**: Low-latency perimeter edge and full-screen screen sync.
- **Valorant Gaming Engine**: Health monitor, damage hit flash, minimap scanner, kill celebration, and spike countdown strobe.
- **Custom Scene Presets**: Save, manage, and recall 1-click lighting scenes.
- **System Tray Integration**: Background minimization with quick control actions.
- **Notification Flash Overlay**: Instant UDP flash bursts with automatic state restoration.