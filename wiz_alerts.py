import json
import socket
import threading
import time
from typing import Optional, List


class WizNotificationAlerts:
    PATTERNS = {
        'high': {'flashes': 4, 'interval': 0.10, 'rgb': (255, 0, 0)},
        'low': {'flashes': 2, 'interval': 0.35, 'rgb': (255, 180, 0)},
        'default': {'flashes': 2, 'interval': 0.20, 'rgb': (255, 140, 0)}
    }

    def __init__(self, bulb_ip: str):
        self.bulb_ip = bulb_ip
        self.busy = False

    def set_bulb_ip(self, bulb_ip: str):
        self.bulb_ip = bulb_ip

    def trigger_alert_async(self, preset: str = 'default', active_sync_objects: list = None):
        if self.busy:
            return
        self.busy = True
        thread = threading.Thread(target=self._run_alert, args=(preset, active_sync_objects or []), daemon=True)
        thread.start()

    def _run_alert(self, preset: str, active_sync_objects: list):
        config = self.PATTERNS.get(preset, self.PATTERNS['default'])
        flashes = config['flashes']
        interval = config['interval']
        r, g, b = config['rgb']

        for sync_obj in active_sync_objects:
            if sync_obj and hasattr(sync_obj, 'pause'):
                sync_obj.pause()

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(1.5)

        try:
            # 1. Capture current state via UDP query if possible
            saved_state = None
            try:
                query_payload = json.dumps({"method": "getPilot"}).encode('utf-8')
                sock.sendto(query_payload, (self.bulb_ip, 38899))
                data, _ = sock.recvfrom(2048)
                resp = json.loads(data.decode('utf-8'))
                saved_state = resp.get('result', {})
            except Exception:
                pass

            # 2. Fast UDP Flash loop
            flash_payload = json.dumps({
                "method": "setPilot",
                "params": {"r": r, "g": g, "b": b, "dimming": 100, "state": True}
            }).encode('utf-8')

            dim_payload = json.dumps({
                "method": "setPilot",
                "params": {"dimming": 10, "state": True}
            }).encode('utf-8')

            for _ in range(flashes):
                try:
                    sock.sendto(flash_payload, (self.bulb_ip, 38899))
                    time.sleep(interval)
                    sock.sendto(dim_payload, (self.bulb_ip, 38899))
                    time.sleep(interval)
                except Exception:
                    pass

            # 3. Restore previous light state
            if saved_state:
                try:
                    restore_params = {}
                    if not saved_state.get('state', True):
                        restore_params = {"state": False}
                    else:
                        restore_params["state"] = True
                        if 'dimming' in saved_state:
                            restore_params['dimming'] = saved_state['dimming']
                        if 'r' in saved_state and 'g' in saved_state and 'b' in saved_state:
                            restore_params['r'] = saved_state['r']
                            restore_params['g'] = saved_state['g']
                            restore_params['b'] = saved_state['b']
                        elif 'temp' in saved_state:
                            restore_params['temp'] = saved_state['temp']

                    restore_payload = json.dumps({
                        "method": "setPilot",
                        "params": restore_params
                    }).encode('utf-8')
                    sock.sendto(restore_payload, (self.bulb_ip, 38899))
                except Exception:
                    pass

        finally:
            try:
                sock.close()
            except Exception:
                pass
            for sync_obj in active_sync_objects:
                if sync_obj and hasattr(sync_obj, 'resume'):
                    sync_obj.resume()
            self.busy = False
