#!/usr/bin/env python3
"""Ultra-low latency Screen Ambilight synchronization engine for WiZ smart bulbs."""

import colorsys
import json
import socket
import threading
import time
from typing import Optional, Tuple
import mss
import numpy as np
from pywizlight.utils import percent_to_hex


class WizScreenSync:
    PRESETS = {
        'high': {'interval': 0.02, 'alpha': 0.85, 'sat_boost': 1.6},
        'low': {'interval': 0.15, 'alpha': 0.20, 'sat_boost': 1.2},
        'default': {'interval': 0.05, 'alpha': 0.45, 'sat_boost': 1.4}
    }

    def __init__(self, bulb_ip: str, preset: str = 'default'):
        self.bulb_ip = bulb_ip
        self.preset = preset if preset in self.PRESETS else 'default'
        self.running = False
        self.paused = False
        self.thread: Optional[threading.Thread] = None
        self.current_rgb: Optional[Tuple[int, int, int]] = None
        self.last_sent_rgb: Optional[Tuple[int, int, int]] = None
        self.last_sent_brightness: Optional[int] = None
        self.brightness = 100
        self.custom_interval: Optional[float] = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def start(self):
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.0)

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def set_preset(self, preset: str):
        if preset in self.PRESETS:
            self.preset = preset

    def set_interval(self, interval_sec: float):
        self.custom_interval = max(0.005, min(0.5, interval_sec))

    def set_brightness(self, brightness: int):
        self.brightness = max(0, min(100, brightness))

    def _send_udp_rgb(self, r: int, g: int, b: int, brightness: int):
        dimming = percent_to_hex(brightness)
        payload = json.dumps({
            "method": "setPilot",
            "params": {"r": r, "g": g, "b": b, "dimming": dimming}
        }).encode('utf-8')
        try:
            self.sock.sendto(payload, (self.bulb_ip, 38899))
        except Exception:
            pass

    def _send_udp_colortemp(self, kelvin: int, brightness: int):
        dimming = percent_to_hex(brightness)
        payload = json.dumps({
            "method": "setPilot",
            "params": {"temp": kelvin, "dimming": dimming}
        }).encode('utf-8')
        try:
            self.sock.sendto(payload, (self.bulb_ip, 38899))
        except Exception:
            pass

    def _extract_vibrant_color(self, img_np: np.ndarray, sat_boost: float) -> Tuple[Tuple[int, int, int], bool, int]:
        sampled = img_np[::16, ::16, :3]
        b = sampled[:, :, 0].ravel() / 255.0
        g = sampled[:, :, 1].ravel() / 255.0
        r = sampled[:, :, 2].ravel() / 255.0

        v_vals = np.maximum(np.maximum(r, g), b)
        valid_mask = v_vals > 0.15

        if not np.any(valid_mask):
            return (255, 255, 255), False, 4000

        r_valid = r[valid_mask]
        g_valid = g[valid_mask]
        b_valid = b[valid_mask]

        max_c = np.maximum(np.maximum(r_valid, g_valid), b_valid)
        min_c = np.minimum(np.minimum(r_valid, g_valid), b_valid)
        sat_proxy = max_c - min_c

        max_sat = np.max(sat_proxy)
        if max_sat < 0.12:
            avg_r = np.mean(r_valid)
            avg_b = np.mean(b_valid)
            if avg_b > avg_r:
                estimated_temp = int(4500 + min(2000, (avg_b - avg_r) * 4000))
            else:
                estimated_temp = int(4000 - min(1500, (avg_r - avg_b) * 3000))
            return (255, 255, 255), False, max(2200, min(6500, estimated_temp))

        top_indices = np.argsort(sat_proxy)[-int(len(sat_proxy) * 0.10):]
        best_r = np.mean(r_valid[top_indices])
        best_g = np.mean(g_valid[top_indices])
        best_b = np.mean(b_valid[top_indices])

        h, s, v = colorsys.rgb_to_hsv(best_r, best_g, best_b)
        s = min(1.0, s * sat_boost)
        v = max(0.4, v)

        r_out, g_out, b_out = colorsys.hsv_to_rgb(h, s, v)
        target_rgb = (int(r_out * 255), int(g_out * 255), int(b_out * 255))
        return target_rgb, True, 4000

    def _run_loop(self):
        with mss.mss() as sct:
            monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]

            while self.running:
                t_start = time.perf_counter()
                config = self.PRESETS.get(self.preset, self.PRESETS['default'])
                interval = self.custom_interval if self.custom_interval is not None else config['interval']
                alpha = config['alpha']
                sat_boost = config['sat_boost']

                if not self.paused:
                    try:
                        sct_img = sct.grab(monitor)
                        img_np = np.frombuffer(sct_img.bgra, dtype=np.uint8).reshape((sct_img.height, sct_img.width, 4))
                        
                        target_rgb, is_rgb_mode, kelvin = self._extract_vibrant_color(img_np, sat_boost)

                        if is_rgb_mode:
                            if self.current_rgb is None:
                                self.current_rgb = target_rgb
                            else:
                                r_curr, g_curr, b_curr = self.current_rgb
                                r_new = int(r_curr + alpha * (target_rgb[0] - r_curr))
                                g_new = int(g_curr + alpha * (target_rgb[1] - g_curr))
                                b_new = int(b_curr + alpha * (target_rgb[2] - b_curr))
                                self.current_rgb = (r_new, g_new, b_new)

                            if self.last_sent_rgb is None or self.last_sent_brightness != self.brightness or \
                               sum(abs(a - b) for a, b in zip(self.current_rgb, self.last_sent_rgb)) >= 3:
                                self._send_udp_rgb(self.current_rgb[0], self.current_rgb[1], self.current_rgb[2], self.brightness)
                                self.last_sent_rgb = self.current_rgb
                                self.last_sent_brightness = self.brightness
                        else:
                            self._send_udp_colortemp(kelvin, self.brightness)
                    except Exception:
                        pass

                elapsed = time.perf_counter() - t_start
                sleep_time = max(0.001, interval - elapsed)
                time.sleep(sleep_time)
