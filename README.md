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

## Requirements

- Python 3.6+
- pywizlight library (`pip install pywizlight`)
- Wiz bulb connected to your Wi-Fi network (2.4GHz recommended)
- Laptop on the same network as the bulb

## Notes

- Make sure your laptop and bulb are on the same Wi-Fi network
- The bulb must be powered on and connected to Wi-Fi
- If you change your Wi-Fi network, you may need to rediscover the bulb
- The GUI updates bulb status every 5 seconds

## Troubleshooting

If the scripts can't find your bulb:
1. Verify the bulb is powered on
2. Confirm your laptop is on the same Wi-Fi network as the bulb
3. Try running `discover_wiz.py` again
4. Check your router's client list for the bulb's IP address
5. Ensure multicast/broadcast traffic is allowed on your network

Enjoy controlling your Wiz bulb from your laptop!