#!/usr/bin/env python3
"""
Discover Wiz bulbs on the local network.
Production-grade discovery module with dynamic broadcast detection and safe state parsing.
"""

import asyncio
import socket
import ipaddress
import sys
from pywizlight import wizlight, discovery


def get_local_broadcast_addresses():
    """
    Dynamically detect local IPv4 broadcast addresses across all active network interfaces,
    using RFC 919 standard broadcast discovery.
    """
    broadcasts = []
    
    # 1. Probe primary route interface
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        if local_ip and not local_ip.startswith("127."):
            ip_obj = ipaddress.IPv4Interface(f"{local_ip}/255.255.255.0")
            b_addr = str(ip_obj.network.broadcast_address)
            if b_addr not in broadcasts:
                broadcasts.append(b_addr)
    except Exception:
        pass

    # 2. Probe all local host interface IPs
    try:
        hostname = socket.gethostname()
        for ip in socket.gethostbyname_ex(hostname)[2]:
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                ip_obj = ipaddress.IPv4Interface(f"{ip}/255.255.255.0")
                b_addr = str(ip_obj.network.broadcast_address)
                if b_addr not in broadcasts:
                    broadcasts.append(b_addr)
    except Exception:
        pass

    # 3. Standard universal limited broadcast (RFC 919)
    if "255.255.255.255" not in broadcasts:
        broadcasts.append("255.255.255.255")
        
    return broadcasts


async def discover_bulbs_list(wait_time: float = 1.0) -> list:
    """
    Fast programmatic discovery helper. Returns discovered bulbs in ~1s.
    """
    seen_ips = set()
    unique_bulbs = []
    
    broadcast_addresses = get_local_broadcast_addresses()
    for broadcast in broadcast_addresses:
        try:
            found = await asyncio.wait_for(
                discovery.discover_lights(broadcast_space=broadcast, wait_time=int(max(1, wait_time))),
                timeout=wait_time + 0.5
            )
            if found:
                for b in found:
                    if b.ip not in seen_ips:
                        seen_ips.add(b.ip)
                        unique_bulbs.append(b)
                if unique_bulbs:
                    return unique_bulbs
        except Exception:
            continue
    return unique_bulbs


async def discover_bulbs():
    """
    Discover all Wiz bulbs on the local network safely and print detailed diagnostics.
    """
    print("Discovering Wiz bulbs on your network...")
    print("Make sure your bulb is powered on and connected to Wi-Fi.\n")
    
    bulbs = await discover_bulbs_list(wait_time=3)

    if not bulbs:
        print("No Wiz bulbs discovered on your local network.")
        print("Please check:")
        print("1. Bulb is plugged in and powered ON.")
        print("2. Bulb and laptop are connected to the same Wi-Fi router (2.4GHz or 5GHz band).")
        print("3. Router firewall allows local UDP broadcast traffic (port 38899).")
        return []

    print(f"Found {len(bulbs)} bulb(s):\n")
    for i, bulb in enumerate(bulbs, 1):
        print(f"{i}. Bulb IP: {bulb.ip}")
        try:
            bulb_obj = wizlight(bulb.ip)
            await asyncio.wait_for(bulb_obj.updateState(), timeout=4.0)
            
            state = bulb_obj.state
            if state is not None:
                is_on = state.get_state() if hasattr(state, 'get_state') else bool(state)
                brightness = state.get_brightness() if hasattr(state, 'get_brightness') else getattr(state, 'brightness', None)
                color_temp = state.get_colortemp() if hasattr(state, 'get_colortemp') else getattr(state, 'color_temp', None)
                rgb = state.get_rgb() if hasattr(state, 'get_rgb') else getattr(state, 'rgb', None)
                
                print(f"   Power State : {'ON' if is_on else 'OFF'}")
                if brightness is not None:
                    print(f"   Brightness  : {brightness}%")
                if color_temp is not None:
                    print(f"   Color Temp  : {color_temp}K")
                if rgb is not None:
                    print(f"   RGB Color   : {rgb}")
            else:
                print("   State       : Response received (Details unavailable)")
        except Exception as e:
            print(f"   Could not fetch state details: {e}")
        print()

    return bulbs


if __name__ == "__main__":
    try:
        bulbs = asyncio.run(discover_bulbs())
        if bulbs:
            print("Discovery complete! Save your bulb's IP address for CLI or GUI usage.")
        else:
            sys.exit(1)
    except KeyboardInterrupt:
        print("\nDiscovery cancelled by user.")
    except Exception as e:
        print(f"\nDiscovery error: {e}", file=sys.stderr)
        sys.exit(1)