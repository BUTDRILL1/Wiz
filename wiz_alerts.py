#!/usr/bin/env python3
"""Notification alert overlay system for WiZ smart bulbs."""

import asyncio
import threading
import time
from typing import Optional
from pywizlight import wizlight, PilotBuilder
from pywizlight.utils import percent_to_hex


class WizNotificationAlerts:
    PATTERNS = {
        'high': {'flashes': 4, 'interval': 0.10, 'rgb': (255, 0, 0)},
        'low': {'flashes': 2, 'interval': 0.35, 'rgb': (255, 180, 0)},
        'default': {'flashes': 2, 'interval': 0.20, 'rgb': (255, 140, 0)}
    }

    def __init__(self, bulb_ip: str):
        self.bulb_ip = bulb_ip
        self.busy = False

    def trigger_alert_async(self, preset: str = 'default', active_sync_objects: list = None):
        if self.busy:
            return
        self.busy = True
        thread = threading.Thread(target=self._run_alert, args=(preset, active_sync_objects or []), daemon=True)
        thread.start()

    def _run_alert(self, preset: str, active_sync_objects: list):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        bulb = wizlight(self.bulb_ip)

        config = self.PATTERNS.get(preset, self.PATTERNS['default'])
        flashes = config['flashes']
        interval = config['interval']
        rgb = config['rgb']

        for sync_obj in active_sync_objects:
            if sync_obj and hasattr(sync_obj, 'pause'):
                sync_obj.pause()

        try:
            saved_state = None
            try:
                loop.run_until_complete(asyncio.wait_for(bulb.updateState(), timeout=2.0))
                saved_state = bulb.state
            except Exception:
                pass

            flash_pilot = PilotBuilder(rgb=rgb, brightness=percent_to_hex(100))
            off_pilot = PilotBuilder(brightness=percent_to_hex(10))

            for _ in range(flashes):
                try:
                    loop.run_until_complete(asyncio.wait_for(bulb.turn_on(flash_pilot), timeout=1.0))
                    time.sleep(interval)
                    loop.run_until_complete(asyncio.wait_for(bulb.turn_on(off_pilot), timeout=1.0))
                    time.sleep(interval)
                except Exception:
                    pass

            if saved_state is not None:
                try:
                    is_on = saved_state.get_state() if hasattr(saved_state, 'get_state') else bool(saved_state)
                    if is_on:
                        b_val = saved_state.get_brightness() if hasattr(saved_state, 'get_brightness') else 100
                        t_val = saved_state.get_colortemp() if hasattr(saved_state, 'get_colortemp') else None
                        rgb_val = saved_state.get_rgb() if hasattr(saved_state, 'get_rgb') else None
                        
                        b_hex = percent_to_hex(b_val)
                        if rgb_val:
                            restore_pilot = PilotBuilder(rgb=rgb_val, brightness=b_hex)
                        elif t_val:
                            restore_pilot = PilotBuilder(colortemp=t_val, brightness=b_hex)
                        else:
                            restore_pilot = PilotBuilder(brightness=b_hex)
                            
                        loop.run_until_complete(asyncio.wait_for(bulb.turn_on(restore_pilot), timeout=1.5))
                    else:
                        loop.run_until_complete(asyncio.wait_for(bulb.turn_off(), timeout=1.5))
                except Exception:
                    pass

        finally:
            for sync_obj in active_sync_objects:
                if sync_obj and hasattr(sync_obj, 'resume'):
                    sync_obj.resume()
            self.busy = False
            loop.close()
