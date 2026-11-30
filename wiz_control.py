#!/usr/bin/env python3
"""
Wiz Bulb CLI Controller
Production-grade CLI interface to query and control Wiz smart bulbs over local UDP network.
"""

import argparse
import asyncio
import ipaddress
import sys
from typing import Dict, Any, Optional, Tuple
from pywizlight import wizlight, PilotBuilder
from pywizlight.utils import percent_to_hex

from wiz_color import color_corrector


class WizBulbController:
    """Production controller class for managing a WiZ LED light bulb."""

    def __init__(self, bulb_ip: str, timeout: float = 4.0):
        """
        Initialize bulb controller with validated IP address.
        
        Args:
            bulb_ip: IPv4 address string of the Wiz bulb
            timeout: Network timeout in seconds for UDP operations
        """
        self.bulb_ip = self.validate_ip(bulb_ip)
        self.timeout = timeout
        self.bulb = wizlight(self.bulb_ip)

    @staticmethod
    def validate_ip(ip_str: str) -> str:
        """Validate IPv4 address string."""
        try:
            ip = ipaddress.ip_address(ip_str.strip())
            if ip.version != 4:
                raise ValueError("Only IPv4 addresses are supported.")
            return str(ip)
        except ValueError as err:
            raise ValueError(f"Invalid IP address '{ip_str}': {err}")

    async def update_state(self) -> None:
        """Update local bulb state with socket timeout."""
        await asyncio.wait_for(self.bulb.updateState(), timeout=self.timeout)

    async def turn_on(self, brightness: int = 100, color_temp: Optional[int] = None,
                      rgb: Optional[Tuple[int, int, int]] = None) -> None:
        """
        Turn on bulb with given parameters.
        
        Args:
            brightness: Brightness percentage (0-100)
            color_temp: Color temperature in Kelvin (2200-6500)
            rgb: RGB color tuple (r, g, b) each 0-255
        """
        if not (0 <= brightness <= 100):
            raise ValueError("Brightness must be between 0 and 100.")
        
        brightness_hex = percent_to_hex(brightness)
            
        if rgb:
            r, g, b = rgb
            if not (0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255):
                raise ValueError("RGB components must be between 0 and 255.")
            pilot = PilotBuilder(rgb=(r, g, b), brightness=brightness_hex)
        elif color_temp:
            if not (2200 <= color_temp <= 6500):
                raise ValueError("Color temperature must be between 2200K and 6500K.")
            pilot = PilotBuilder(colortemp=color_temp, brightness=brightness_hex)
        else:
            pilot = PilotBuilder(brightness=brightness_hex)

        await asyncio.wait_for(self.bulb.turn_on(pilot), timeout=self.timeout)

    async def turn_off(self) -> None:
        """Turn off the bulb."""
        await asyncio.wait_for(self.bulb.turn_off(), timeout=self.timeout)

    async def set_brightness(self, brightness: int) -> None:
        """Set brightness percentage (0-100)."""
        if not (0 <= brightness <= 100):
            raise ValueError("Brightness must be between 0 and 100.")
        brightness_hex = percent_to_hex(brightness)
        await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(brightness=brightness_hex)), timeout=self.timeout)

    async def set_color_temperature(self, color_temp: int, brightness: int = 100) -> None:
        """Set color temperature (2200-6500K) and brightness."""
        if not (2200 <= color_temp <= 6500):
            raise ValueError("Color temperature must be between 2200K and 6500K.")
        if not (0 <= brightness <= 100):
            raise ValueError("Brightness must be between 0 and 100.")
        brightness_hex = percent_to_hex(brightness)
        await asyncio.wait_for(self.bulb.turn_on(PilotBuilder(colortemp=color_temp, brightness=brightness_hex)), timeout=self.timeout)

    async def set_rgb_color(self, r: int, g: int, b: int, brightness: int = 100) -> None:
        """Set RGB color (0-255 each) and brightness."""
        for val, name in [(r, 'Red'), (g, 'Green'), (b, 'Blue')]:
            if not (0 <= val <= 255):
                raise ValueError(f"{name} value must be between 0 and 255.")
        if not (0 <= brightness <= 100):
            raise ValueError("Brightness must be between 0 and 100.")
        brightness_hex = percent_to_hex(brightness)
        r_o, g_o, b_o, c_o, w_o = color_corrector.map_rgb(r, g, b)
        pilot = (
            PilotBuilder(rgbww=(r_o, g_o, b_o, c_o, w_o), brightness=brightness_hex)
            if (c_o > 0 or w_o > 0)
            else PilotBuilder(rgb=(r_o, g_o, b_o), brightness=brightness_hex)
        )
        await asyncio.wait_for(self.bulb.turn_on(pilot), timeout=self.timeout)

    async def get_state(self) -> Dict[str, Any]:
        """
        Extract parsed bulb state.
        
        Returns:
            Dictionary with parsed bulb parameters
        """
        await self.update_state()
        state = self.bulb.state
        if state is None:
            return {'ip': self.bulb_ip, 'state': False, 'brightness': None, 'color_temp': None, 'rgb': None}

        is_on = state.get_state() if hasattr(state, 'get_state') else bool(state)
        pilot_res = getattr(state, 'pilotResult', None) or {}
        if 'dimming' in pilot_res and pilot_res['dimming'] is not None:
            brightness = max(0, min(100, int(pilot_res['dimming'])))
        else:
            raw_b = state.get_brightness() if hasattr(state, 'get_brightness') else None
            brightness = max(0, min(100, round(raw_b * 100 / 255))) if raw_b is not None else None
        color_temp = state.get_colortemp() if hasattr(state, 'get_colortemp') else getattr(state, 'color_temp', None)
        rgb = state.get_rgb() if hasattr(state, 'get_rgb') else getattr(state, 'rgb', None)

        return {
            'ip': self.bulb_ip,
            'state': is_on,
            'brightness': brightness,
            'color_temp': color_temp,
            'rgb': rgb
        }


def build_parser() -> argparse.ArgumentParser:
    """Build command line argument parser."""
    parser = argparse.ArgumentParser(
        description="Production CLI to control Wiz LED light bulbs over Wi-Fi."
    )
    parser.add_argument("ip", help="IP address of the WiZ bulb (e.g. 192.168.1.10)")
    
    subparsers = parser.add_subparsers(dest="action", help="Action to perform")
    
    # Subcommands
    subparsers.add_parser("on", help="Turn bulb on")
    subparsers.add_parser("off", help="Turn bulb off")
    subparsers.add_parser("state", help="Get current bulb state")
    
    b_parser = subparsers.add_parser("brightness", help="Set brightness (0-100)")
    b_parser.add_argument("val", type=int, help="Brightness value 0-100")
    
    t_parser = subparsers.add_parser("temperature", help="Set color temperature in Kelvin (2200-6500)")
    t_parser.add_argument("kelvin", type=int, help="Temperature 2200-6500K")
    t_parser.add_argument("brightness", type=int, nargs="?", default=100, help="Brightness 0-100")
    
    c_parser = subparsers.add_parser("rgb", help="Set RGB color (0-255 each)")
    c_parser.add_argument("r", type=int, help="Red 0-255")
    c_parser.add_argument("g", type=int, help="Green 0-255")
    c_parser.add_argument("b", type=int, help="Blue 0-255")
    c_parser.add_argument("brightness", type=int, nargs="?", default=100, help="Brightness 0-100")
    
    return parser


async def main_async():
    parser = build_parser()
    args = parser.parse_args()

    if not args.action:
        args.action = "state"

    controller = WizBulbController(args.ip)

    if args.action == "on":
        await controller.turn_on()
        print(f"Bulb at {args.ip} turned ON.")
    elif args.action == "off":
        await controller.turn_off()
        print(f"Bulb at {args.ip} turned OFF.")
    elif args.action == "brightness":
        await controller.set_brightness(args.val)
        print(f"Bulb at {args.ip} brightness set to {args.val}%.")
    elif args.action == "temperature":
        await controller.set_color_temperature(args.kelvin, args.brightness)
        print(f"Bulb at {args.ip} temperature set to {args.kelvin}K at {args.brightness}% brightness.")
    elif args.action == "rgb":
        await controller.set_rgb_color(args.r, args.g, args.b, args.brightness)
        print(f"Bulb at {args.ip} RGB color set to ({args.r}, {args.g}, {args.b}) at {args.brightness}% brightness.")
    elif args.action == "state":
        state = await controller.get_state()
        p_state = "ON" if state['state'] else "OFF"
        info = [f"Bulb at {state['ip']}: Power {p_state}"]
        if state['brightness'] is not None:
            info.append(f"Brightness: {state['brightness']}%")
        if state['color_temp'] is not None:
            info.append(f"Color Temp: {state['color_temp']}K")
        if state['rgb'] is not None:
            info.append(f"RGB: {state['rgb']}")
        print(" | ".join(info))


def main():
    try:
        asyncio.run(main_async())
    except ValueError as val_err:
        print(f"Input Error: {val_err}", file=sys.stderr)
        sys.exit(1)
    except asyncio.TimeoutError:
        print("Network Error: Connection to WiZ bulb timed out. Check IP and Wi-Fi connection.", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Execution Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()