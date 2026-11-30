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


def _get_local_ips() -> list:
    """Collect all non-loopback, non-link-local IPv4 addresses on this host."""
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        if local_ip and not local_ip.startswith("127.") and not local_ip.startswith("169.254."):
            ips.append(local_ip)
    except Exception:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass

    return ips


def get_local_broadcast_addresses():
    """
    Dynamically detect local IPv4 broadcast addresses across all active network interfaces,
    using RFC 919 standard broadcast discovery.
    """
    broadcasts = ["255.255.255.255"]
    for ip in _get_local_ips():
        try:
            b_addr = str(ipaddress.IPv4Interface(f"{ip}/255.255.255.0").network.broadcast_address)
            if b_addr not in broadcasts:
                broadcasts.append(b_addr)
        except Exception:
            pass
    return broadcasts


def _udp_broadcast_scan(wait_time: float = 1.0) -> list:
    """
    Send fast WiZ UDP getPilot broadcasts from every local IPv4 interface (plus 0.0.0.0)
    so multi-homed Windows/Linux hosts (VPN/WSL/Docker) always reach the Wi-Fi LAN.
    """
    import json
    import time

    payload = json.dumps({"method": "getPilot", "params": {}}).encode("utf-8")
    broadcasts = get_local_broadcast_addresses()
    bind_ips = _get_local_ips() + ["0.0.0.0"]

    sockets = []
    for bip in bind_ips:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setblocking(False)
            sock.bind((bip, 0))
            sockets.append(sock)
        except Exception:
            pass

    if not sockets:
        return []

    seen_ips = set()
    deadline = time.monotonic() + max(0.8, wait_time)
    next_burst = 0.0

    try:
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now >= next_burst:
                for sock in sockets:
                    for b_addr in broadcasts:
                        try:
                            sock.sendto(payload, (b_addr, 38899))
                        except Exception:
                            pass
                next_burst = now + 0.25

            for sock in sockets:
                while True:
                    try:
                        data, (ip, _) = sock.recvfrom(4096)
                        msg = json.loads(data.decode("utf-8"))
                        if isinstance(msg, dict) and "result" in msg:
                            seen_ips.add(ip)
                    except BlockingIOError:
                        break
                    except Exception:
                        break
            time.sleep(0.03)
    finally:
        for sock in sockets:
            try:
                sock.close()
            except Exception:
                pass

    return sorted(seen_ips)


async def discover_bulbs_list(wait_time: float = 1.0) -> list:
    """
    Fast programmatic discovery helper. Probes all local interfaces in parallel via UDP,
    with pywizlight fallback.
    """
    ips = await asyncio.to_thread(_udp_broadcast_scan, wait_time)
    if ips:
        return [wizlight(ip) for ip in ips]

    seen_ips = set()
    unique_bulbs = []
    for broadcast in get_local_broadcast_addresses():
        try:
            found = await asyncio.wait_for(
                discovery.discover_lights(broadcast_space=broadcast, wait_time=int(max(1, wait_time))),
                timeout=wait_time + 1.0
            )
            for b in found or []:
                if b.ip not in seen_ips:
                    seen_ips.add(b.ip)
                    unique_bulbs.append(b)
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
                pilot_res = getattr(state, 'pilotResult', None) or {}
                if 'dimming' in pilot_res and pilot_res['dimming'] is not None:
                    brightness = max(0, min(100, int(pilot_res['dimming'])))
                else:
                    raw_b = state.get_brightness() if hasattr(state, 'get_brightness') else None
                    brightness = max(0, min(100, round(raw_b * 100 / 255))) if raw_b is not None else None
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


def main():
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


if __name__ == "__main__":
    main()