#!/usr/bin/env python3
"""
WizValorantEngine: Ultra-low latency Valorant reactive lighting engine for WiZ smart bulbs.
Feeds game-critical information through ambient light with zero cognitive load.
"""

import json
import logging
import socket
import threading
import time
from typing import Dict, List, Optional, Tuple
import mss
import numpy as np

logger = logging.getLogger("WizValorant")


class WizValorantEngine:
    AGENT_PROFILES: Dict[str, Tuple[int, int, int]] = {
        "Sage": (130, 230, 200),
        "Reyna": (180, 50, 200),
        "Jett": (150, 210, 255),
        "Phoenix": (255, 160, 40),
        "Viper": (80, 220, 60),
        "Omen": (100, 50, 180),
        "Killjoy": (255, 220, 50),
        "Chamber": (200, 170, 100),
        "Sova": (60, 130, 220),
        "Fade": (70, 90, 160),
        "Brimstone": (230, 110, 30),
        "Cypher": (200, 200, 230),
        "Default": (200, 200, 200)
    }

    PRESETS = {
        'chill': {'interval': 0.066, 'name': 'Chill (15 FPS)'},
        'competitive': {'interval': 0.033, 'name': 'Competitive (30 FPS)'},
        'ultra': {'interval': 0.020, 'name': 'Ultra (50 FPS)'}
    }

    def __init__(self, bulb_ip: str, agent: str = "Sage", preset: str = "competitive"):
        self.bulb_ip = bulb_ip
        self.agent = agent if agent in self.AGENT_PROFILES else "Sage"
        self.preset = preset if preset in self.PRESETS else "competitive"
        self.running = False
        self.paused = False
        self.thread: Optional[threading.Thread] = None
        self.sock: Optional[socket.socket] = None

        # Display calibration defaults (letterbox 1760x990 centered on 1920x1080)
        self.screen_width = 1920
        self.screen_height = 1080
        self.vp_width = 1760
        self.vp_height = 990
        self.offset_x = (self.screen_width - self.vp_width) // 2
        self.offset_y = (self.screen_height - self.vp_height) // 2

        # Feature toggles
        self.enable_hp_monitor = True
        self.enable_damage_flash = True
        self.enable_minimap_scanner = True
        self.enable_kill_flash = True
        self.enable_spike_strobe = True
        self.enable_ult_beacon = True

        # Parameters
        self.hp_threshold = 35
        self.brightness = 100
        self.custom_interval: Optional[float] = None

        # Live State Tracking
        self.current_state_label = "IDLE"
        self.current_rgb = self.AGENT_PROFILES.get(self.agent, (200, 200, 200))
        self.last_sent_rgb: Optional[Tuple[int, int, int]] = None
        self.last_sent_brightness: Optional[int] = None
        self.fps_actual = 0.0

        # Spike state
        self.spike_active = False
        self.spike_start_time = 0.0
        self.spike_last_seen = 0.0

        # Flash states
        self.override_until = 0.0
        self.override_rgb = (255, 0, 0)
        self.override_brightness = 100

        # Baseline history
        self.last_kill_val = 0.0
        self.last_ult_val = 0.0
        self.last_minimap_red_count = 0

    def set_bulb_ip(self, bulb_ip: str):
        self.bulb_ip = bulb_ip

    def set_agent(self, agent: str):
        if agent in self.AGENT_PROFILES:
            self.agent = agent

    def set_preset(self, preset: str):
        if preset in self.PRESETS:
            self.preset = preset

    def set_brightness(self, brightness: int):
        self.brightness = max(10, min(100, int(brightness)))

    def set_viewport(self, screen_w: int, screen_h: int, vp_w: int, vp_h: int):
        self.screen_width = max(640, screen_w)
        self.screen_height = max(480, screen_h)
        self.vp_width = max(640, min(self.screen_width, vp_w))
        self.vp_height = max(480, min(self.screen_height, vp_h))
        self.offset_x = (self.screen_width - self.vp_width) // 2
        self.offset_y = (self.screen_height - self.vp_height) // 2

    def auto_calibrate_display(self):
        """Auto-detect resolution and active letterbox borders."""
        try:
            with mss.mss() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                self.screen_width = monitor['width']
                self.screen_height = monitor['height']
                
                # Check for standard 1760x990 on 1080p or default to full resolution
                if self.screen_width == 1920 and self.screen_height == 1080:
                    self.vp_width = 1760
                    self.vp_height = 990
                else:
                    self.vp_width = self.screen_width
                    self.vp_height = self.screen_height

                self.offset_x = (self.screen_width - self.vp_width) // 2
                self.offset_y = (self.screen_height - self.vp_height) // 2
                return True
        except Exception as e:
            logger.warning(f"Auto-calibrate error: {e}")
            return False

    def get_telemetry(self) -> dict:
        spike_rem = None
        if self.spike_active:
            elapsed = time.time() - self.spike_start_time
            spike_rem = max(0.0, 45.0 - elapsed)

        return {
            'running': self.running and not self.paused,
            'agent': self.agent,
            'status': self.current_state_label,
            'rgb': self.current_rgb,
            'brightness': self.brightness,
            'fps': round(self.fps_actual, 1),
            'spike_active': self.spike_active,
            'spike_remaining': round(spike_rem, 1) if spike_rem is not None else None,
            'preset': self.preset
        }

    def start(self):
        if self.running:
            return
        if self.sock is None:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.last_sent_rgb = None
        self.last_sent_brightness = None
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

    def _send_udp_rgb(self, r: int, g: int, b: int, brightness: int, force: bool = False):
        dimming = max(10, min(100, int(brightness)))
        rgb = (int(r), int(g), int(b))
        
        # Debounce duplicate packets unless forced or state changed
        if not force and self.last_sent_rgb == rgb and self.last_sent_brightness == dimming:
            return

        payload = json.dumps({
            "method": "setPilot",
            "params": {"r": rgb[0], "g": rgb[1], "b": rgb[2], "dimming": dimming, "state": True}
        }).encode('utf-8')

        try:
            if self.sock:
                self.sock.sendto(payload, (self.bulb_ip, 38899))
                self.last_sent_rgb = rgb
                self.last_sent_brightness = dimming
        except Exception as e:
            logger.debug(f"UDP send error to {self.bulb_ip}: {e}")

    def _get_roi(self, rel_x: float, rel_y: float, rel_w: float, rel_h: float, mon_left: int = 0, mon_top: int = 0) -> dict:
        """Convert relative viewport coordinates to absolute monitor capture rect."""
        abs_x = int(mon_left + self.offset_x + rel_x * self.vp_width)
        abs_y = int(mon_top + self.offset_y + rel_y * self.vp_height)
        abs_w = max(4, int(rel_w * self.vp_width))
        abs_h = max(4, int(rel_h * self.vp_height))
        return {'left': abs_x, 'top': abs_y, 'width': abs_w, 'height': abs_h}

    def _run_loop(self):
        logger.info("WizValorantEngine thread started.")
        sct = None
        frame_times = []

        try:
            sct = mss.mss()
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            mon_left = mon.get('left', 0)
            mon_top = mon.get('top', 0)

            # Force initial ambient light dispatch
            init_rgb = self.AGENT_PROFILES.get(self.agent, (130, 230, 200))
            self._send_udp_rgb(init_rgb[0], init_rgb[1], init_rgb[2], self.brightness, force=True)

            # Pre-compute ROI bounding boxes
            roi_hp = self._get_roi(0.12, 0.93, 0.08, 0.05, mon_left, mon_top)
            roi_damage_tl = self._get_roi(0.01, 0.01, 0.04, 0.04, mon_left, mon_top)
            roi_damage_tr = self._get_roi(0.95, 0.01, 0.04, 0.04, mon_left, mon_top)
            roi_damage_bl = self._get_roi(0.01, 0.95, 0.04, 0.04, mon_left, mon_top)
            roi_damage_br = self._get_roi(0.95, 0.95, 0.04, 0.04, mon_left, mon_top)
            roi_minimap = self._get_roi(0.02, 0.02, 0.16, 0.22, mon_left, mon_top)
            roi_kill = self._get_roi(0.44, 0.92, 0.12, 0.05, mon_left, mon_top)
            roi_ult = self._get_roi(0.48, 0.95, 0.04, 0.04, mon_left, mon_top)
            roi_spike = self._get_roi(0.48, 0.02, 0.04, 0.05, mon_left, mon_top)

            while self.running:
                t_start = time.perf_counter()

                if self.paused:
                    time.sleep(0.05)
                    continue

                config = self.PRESETS.get(self.preset, self.PRESETS['competitive'])
                interval = self.custom_interval if self.custom_interval is not None else config['interval']
                now = time.time()

                # Recalibrate ROIs dynamically if offsets changed
                roi_hp = self._get_roi(0.12, 0.93, 0.08, 0.05, mon_left, mon_top)
                roi_damage_tl = self._get_roi(0.01, 0.01, 0.04, 0.04, mon_left, mon_top)
                roi_damage_tr = self._get_roi(0.95, 0.01, 0.04, 0.04, mon_left, mon_top)
                roi_minimap = self._get_roi(0.02, 0.02, 0.16, 0.22, mon_left, mon_top)
                roi_kill = self._get_roi(0.44, 0.92, 0.12, 0.05, mon_left, mon_top)
                roi_ult = self._get_roi(0.48, 0.95, 0.04, 0.04, mon_left, mon_top)
                roi_spike = self._get_roi(0.48, 0.02, 0.04, 0.05, mon_left, mon_top)

                # Default ambient base
                target_rgb = self.AGENT_PROFILES.get(self.agent, (200, 200, 200))
                target_brightness = self.brightness
                state_detected = "IDLE"

                # Check active flash overrides (Damage / Kill / Ult Pulse)
                if now < self.override_until:
                    target_rgb = self.override_rgb
                    target_brightness = self.override_brightness
                    self._send_udp_rgb(target_rgb[0], target_rgb[1], target_rgb[2], target_brightness)
                    self.current_rgb = target_rgb
                    time.sleep(max(0.005, interval))
                    continue

                # -------------------------------------------------------------
                # 1. Damage Hit & Low HP Detection
                # -------------------------------------------------------------
                is_taking_damage = False
                is_low_hp = False

                if self.enable_damage_flash:
                    try:
                        # Sample damage vignette corners
                        img_tl = np.array(sct.grab(roi_damage_tl))
                        img_tr = np.array(sct.grab(roi_damage_tr))
                        
                        r_tl = float(np.mean(img_tl[:, :, 2]))
                        g_tl = float(np.mean(img_tl[:, :, 1]))
                        b_tl = float(np.mean(img_tl[:, :, 0]))

                        r_tr = float(np.mean(img_tr[:, :, 2]))
                        g_tr = float(np.mean(img_tr[:, :, 1]))
                        b_tr = float(np.mean(img_tr[:, :, 0]))

                        # Red vignette exceeds blue/green by 1.8x
                        if (r_tl > 110 and r_tl > (g_tl + b_tl) * 0.9) or (r_tr > 110 and r_tr > (g_tr + b_tr) * 0.9):
                            is_taking_damage = True
                    except Exception:
                        pass

                if self.enable_hp_monitor:
                    try:
                        img_hp = np.array(sct.grab(roi_hp))
                        # Valorant HP text is high green/cyan when healthy, diminishes when low
                        g_hp = float(np.mean(img_hp[:, :, 1]))
                        r_hp = float(np.mean(img_hp[:, :, 2]))
                        
                        # When HP is low, green drops below red / dim text
                        if g_hp < 45 and r_hp < 50:
                            is_low_hp = True
                    except Exception:
                        pass

                # -------------------------------------------------------------
                # 2. Kill & Headshot Elimination Flash
                # -------------------------------------------------------------
                is_kill_event = False
                if self.enable_kill_flash:
                    try:
                        img_kill = np.array(sct.grab(roi_kill))
                        bright_val = float(np.mean(img_kill[:, :, :3]))
                        if bright_val > 140 and (bright_val - self.last_kill_val) > 40:
                            is_kill_event = True
                        self.last_kill_val = bright_val
                    except Exception:
                        pass

                # -------------------------------------------------------------
                # 3. Spike Plant & Countdown Strobe
                # -------------------------------------------------------------
                if self.enable_spike_strobe:
                    try:
                        img_spike = np.array(sct.grab(roi_spike))
                        r_spk = float(np.mean(img_spike[:, :, 2]))
                        g_spk = float(np.mean(img_spike[:, :, 1]))
                        b_spk = float(np.mean(img_spike[:, :, 0]))

                        # Red spike beacon icon active in top HUD
                        if r_spk > 120 and r_spk > (g_spk + b_spk) * 1.1:
                            if not self.spike_active:
                                self.spike_active = True
                                self.spike_start_time = now
                            self.spike_last_seen = now
                        else:
                            # Reset spike after 3s of absence
                            if self.spike_active and (now - self.spike_last_seen) > 3.0:
                                self.spike_active = False
                    except Exception:
                        pass

                # -------------------------------------------------------------
                # 4. Minimap Peripheral Motion Alert
                # -------------------------------------------------------------
                is_minimap_ping = False
                if self.enable_minimap_scanner and not is_taking_damage and not self.spike_active:
                    try:
                        img_map = np.array(sct.grab(roi_minimap))
                        r_ch = img_map[:, :, 2]
                        g_ch = img_map[:, :, 1]
                        b_ch = img_map[:, :, 0]
                        # Enemy dots are red/orange
                        enemy_mask = (r_ch > 160) & (g_ch < 80) & (b_ch < 80)
                        red_count = int(np.sum(enemy_mask))
                        if red_count > 15 and red_count > (self.last_minimap_red_count + 8):
                            is_minimap_ping = True
                        self.last_minimap_red_count = red_count
                    except Exception:
                        pass

                # -------------------------------------------------------------
                # Priority Resolution & Lighting Dispatch
                # -------------------------------------------------------------
                if is_kill_event:
                    state_detected = "KILL"
                    self.override_until = now + 0.35
                    self.override_rgb = (255, 215, 0)  # Radiant Gold
                    self.override_brightness = 100
                    target_rgb = self.override_rgb
                    target_brightness = 100

                elif is_taking_damage:
                    state_detected = "DAMAGE"
                    self.override_until = now + 0.25
                    self.override_rgb = (255, 0, 0)  # Blood Red Flash
                    self.override_brightness = 100
                    target_rgb = self.override_rgb
                    target_brightness = 100

                elif is_low_hp:
                    state_detected = "LOW HP"
                    target_rgb = (255, 30, 20)
                    target_brightness = 90

                elif self.spike_active:
                    state_detected = "SPIKE"
                    elapsed = now - self.spike_start_time
                    if elapsed < 20.0:
                        # 0-20s: 1.0s strobe pulse
                        phase = (elapsed % 1.0) < 0.5
                        target_rgb = (255, 80, 0) if phase else (60, 10, 0)
                    elif elapsed < 35.0:
                        # 20-35s: 0.5s strobe pulse
                        phase = (elapsed % 0.5) < 0.25
                        target_rgb = (255, 20, 0) if phase else (30, 0, 0)
                    else:
                        # 35-45s: 0.22s rapid panic strobe
                        phase = (elapsed % 0.22) < 0.11
                        target_rgb = (255, 0, 0) if phase else (255, 255, 255)
                        target_brightness = 100

                elif is_minimap_ping:
                    state_detected = "PING"
                    self.override_until = now + 0.20
                    self.override_rgb = (255, 140, 0)  # Amber peripheral flash
                    self.override_brightness = 90
                    target_rgb = self.override_rgb

                self.current_state_label = state_detected
                self.current_rgb = target_rgb

                # Send packet
                self._send_udp_rgb(target_rgb[0], target_rgb[1], target_rgb[2], target_brightness)

                # FPS calculation
                elapsed_frame = time.perf_counter() - t_start
                frame_times.append(elapsed_frame)
                if len(frame_times) > 30:
                    frame_times.pop(0)
                    self.fps_actual = 1.0 / (sum(frame_times) / len(frame_times))

                sleep_time = max(0.001, interval - elapsed_frame)
                time.sleep(sleep_time)

        except Exception as e:
            logger.error(f"WizValorantEngine runtime error: {e}", exc_info=True)
        finally:
            if sct:
                try:
                    sct.close()
                except Exception:
                    pass
            logger.info("WizValorantEngine thread finished.")
