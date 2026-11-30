#!/usr/bin/env python3
"""Ultra-low latency Screen Ambilight synchronization engine for WiZ smart bulbs."""

import colorsys
import json
import logging
import socket
import threading
import time
from typing import Optional, Tuple
import mss
import numpy as np

from wiz_color import color_corrector

logger = logging.getLogger("WizScreenSync")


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
        self.capture_region = 'full_screen'
        self.sock: Optional[socket.socket] = None

    def set_bulb_ip(self, bulb_ip: str):
        self.bulb_ip = bulb_ip

    def get_telemetry(self) -> dict:
        return {
            'running': self.running and not self.paused,
            'rgb': self.current_rgb or (30, 30, 45),
            'brightness': self.brightness,
            'region': self.capture_region
        }

    def start(self):
        if self.running:
            return
        if self.sock is None:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.running = True
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.0)
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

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

    def set_capture_region(self, region: str):
        valid_regions = ['full_screen', 'top_left', 'top_center', 'top_right', 'mid_left', 'mid_right']
        if region in valid_regions:
            self.capture_region = region
            self.current_rgb = None  # Immediately snap to the new edge color on spatial switch

    def _send_udp_rgb(self, r: int, g: int, b: int, brightness: int):
        dimming = max(10, min(100, int(brightness)))
        payload = json.dumps({
            "method": "setPilot",
            "params": color_corrector.to_pilot_params(r, g, b, dimming)
        }).encode('utf-8')
        try:
            self.sock.sendto(payload, (self.bulb_ip, 38899))
        except Exception as e:
            logger.debug(f"UDP send error to {self.bulb_ip}: {e}")

    def _extract_vibrant_color(self, img_np: np.ndarray, sat_boost: float, edge_direction: str = 'all') -> Tuple[int, int, int]:
        h_img, w_img = img_np.shape[:2]
        if h_img == 0 or w_img == 0:
            return (40, 40, 40)

        stride = max(1, min(h_img, w_img) // 45)
        sampled = img_np[::stride, ::stride, :3]
        sh, sw = sampled.shape[:2]

        b = sampled[:, :, 0] / 255.0
        g = sampled[:, :, 1] / 255.0
        r = sampled[:, :, 2] / 255.0

        # Build 2D bezel-proximity spatial gradient weights (1.0 at outer bezel, 0.4 at inner boundary)
        if edge_direction == 'left':
            grad_x = np.linspace(1.0, 0.4, sw)
            bezel_weights = np.tile(grad_x, (sh, 1))
        elif edge_direction == 'right':
            grad_x = np.linspace(0.4, 1.0, sw)
            bezel_weights = np.tile(grad_x, (sh, 1))
        elif edge_direction == 'top':
            grad_y = np.linspace(1.0, 0.4, sh)[:, None]
            bezel_weights = np.tile(grad_y, (1, sw))
        elif edge_direction == 'top_left':
            grad_x = np.linspace(1.0, 0.4, sw)
            grad_y = np.linspace(1.0, 0.4, sh)[:, None]
            bezel_weights = np.sqrt(grad_x[None, :] * grad_y)
        elif edge_direction == 'top_right':
            grad_x = np.linspace(0.4, 1.0, sw)
            grad_y = np.linspace(1.0, 0.4, sh)[:, None]
            bezel_weights = np.sqrt(grad_x[None, :] * grad_y)
        else:
            bezel_weights = np.ones((sh, sw), dtype=np.float32)

        b_flat = b.ravel()
        g_flat = g.ravel()
        r_flat = r.ravel()
        w_bezel_flat = bezel_weights.ravel()

        v_vals = np.maximum(np.maximum(r_flat, g_flat), b_flat)
        valid_mask = v_vals > 0.08

        if not np.any(valid_mask):
            return (40, 40, 40)

        r_v = r_flat[valid_mask]
        g_v = g_flat[valid_mask]
        b_v = b_flat[valid_mask]
        v_v = v_vals[valid_mask]
        w_v = w_bezel_flat[valid_mask]

        max_c = np.maximum(np.maximum(r_v, g_v), b_v)
        min_c = np.minimum(np.minimum(r_v, g_v), b_v)
        sat_proxy = max_c - min_c

        max_sat = float(np.max(sat_proxy))

        if max_sat >= 0.12:
            # Vibrant scene: isolate pixels matching top saturation
            sig_mask = sat_proxy >= max(0.12, max_sat * 0.60)
            color_weights = (sat_proxy[sig_mask] ** 2.0) * (v_v[sig_mask] ** 1.5) * w_v[sig_mask] + 1e-6
            best_r = float(np.average(r_v[sig_mask], weights=color_weights))
            best_g = float(np.average(g_v[sig_mask], weights=color_weights))
            best_b = float(np.average(b_v[sig_mask], weights=color_weights))

            h, s, v = colorsys.rgb_to_hsv(best_r, best_g, best_b)
            s = min(1.0, s * sat_boost)
            v = max(0.25, v)
            r_out, g_out, b_out = colorsys.hsv_to_rgb(h, s, v)
        else:
            # Desaturated / dark / neutral scene: faithfully represent the edge brightness and warmth
            lum_weights = (v_v ** 1.5) * w_v + 1e-6
            best_r = float(np.average(r_v, weights=lum_weights))
            best_g = float(np.average(g_v, weights=lum_weights))
            best_b = float(np.average(b_v, weights=lum_weights))

            # Warm white bias for natural room lighting on desaturated screens
            r_out = min(1.0, best_r * 1.05)
            g_out = min(1.0, best_g * 0.98)
            b_out = min(1.0, best_b * 0.90)

        return (int(r_out * 255), int(g_out * 255), int(b_out * 255))

    def _run_loop(self):
        with mss.MSS() as sct:
            monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]

            while self.running:
                t_start = time.perf_counter()
                config = self.PRESETS.get(self.preset, self.PRESETS['default'])
                interval = self.custom_interval if self.custom_interval is not None else config['interval']
                alpha = config['alpha']
                sat_boost = config['sat_boost']

                if not self.paused:
                    try:
                        bbox = monitor
                        edge_direction = 'all'

                        if self.capture_region != 'full_screen':
                            mon_x, mon_y = monitor["left"], monitor["top"]
                            mon_w, mon_h = monitor["width"], monitor["height"]
                            
                            # True Edge Perimeter Strips
                            if self.capture_region == 'mid_left':
                                bbox = {"left": mon_x, "top": mon_y + int(mon_h * 0.10), "width": int(mon_w * 0.15), "height": int(mon_h * 0.80)}
                                edge_direction = 'left'
                            elif self.capture_region == 'mid_right':
                                bbox = {"left": mon_x + int(mon_w * 0.85), "top": mon_y + int(mon_h * 0.10), "width": int(mon_w * 0.15), "height": int(mon_h * 0.80)}
                                edge_direction = 'right'
                            elif self.capture_region == 'top_left':
                                bbox = {"left": mon_x, "top": mon_y, "width": int(mon_w * 0.30), "height": int(mon_h * 0.25)}
                                edge_direction = 'top_left'
                            elif self.capture_region == 'top_center':
                                bbox = {"left": mon_x + int(mon_w * 0.25), "top": mon_y, "width": int(mon_w * 0.50), "height": int(mon_h * 0.20)}
                                edge_direction = 'top'
                            elif self.capture_region == 'top_right':
                                bbox = {"left": mon_x + int(mon_w * 0.70), "top": mon_y, "width": int(mon_w * 0.30), "height": int(mon_h * 0.25)}
                                edge_direction = 'top_right'

                        sct_img = sct.grab(bbox)
                        img_np = np.frombuffer(sct_img.bgra, dtype=np.uint8).reshape((sct_img.height, sct_img.width, 4))
                        
                        target_rgb = self._extract_vibrant_color(img_np, sat_boost, edge_direction)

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
                    except Exception as err:
                        logger.debug(f"Screen capture frame error: {err}")

                elapsed = time.perf_counter() - t_start
                sleep_time = max(0.001, interval - elapsed)
                time.sleep(sleep_time)
