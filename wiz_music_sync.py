#!/usr/bin/env python3
"""Ultra-low latency audio-reactive music synchronization engine for WiZ smart bulbs."""

import collections
import colorsys
import json
import logging
import math
import os
import random
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Optional, Tuple
import numpy as np
try:
    import pyaudiowpatch as pyaudio
    HAS_WASAPI = hasattr(pyaudio, 'paWASAPI')
except ImportError:
    try:
        import pyaudio
        HAS_WASAPI = False
    except ImportError:
        pyaudio = None
        HAS_WASAPI = False

try:
    import sounddevice as sd
except (ImportError, OSError):
    sd = None

from wiz_color import color_corrector
from wiz_onset import MultiBandOnsetDetector
from wiz_strobe import StrobeController
from wiz_tempo import TempoTracker

logger = logging.getLogger("WizMusicSync")
BUFFER_SIZE = 512
SAMPLE_RATE_DEFAULT = 48000
FFT_SIZE = 2048
BACKLOG_MAX_HOPS = 4
SILENCE_RMS = 0.0025
SILENCE_HOPS = 18
IDLE_TIMEOUT = 0.12
WIZ_PORT = 38899


class WizMusicSync:
    PRESETS = {
        'high': {
            'interval': 0.02,
            'alpha_bass': 0.85,
            'alpha_mid': 0.60,
            'alpha_high': 0.90,
            'min_b': 20,
            'max_b': 100,
            'sens': 2.5
        },
        'low': {
            'interval': 0.15,
            'alpha_bass': 0.25,
            'alpha_mid': 0.15,
            'alpha_high': 0.20,
            'min_b': 35,
            'max_b': 80,
            'sens': 1.2
        },
        'default': {
            'interval': 0.05,
            'alpha_bass': 0.50,
            'alpha_mid': 0.35,
            'alpha_high': 0.45,
            'min_b': 30,
            'max_b': 100,
            'sens': 1.8
        }
    }

    THEMES = {
        'rainbow': {'mode': 'cycle'},
        'club': {
            'mode': 'bass_strobe',
            'palette': [
                (255, 0, 40),    # Neon Red
                (255, 0, 130),   # Hot Pink
                (150, 0, 255),   # Ultraviolet / Purple
                (0, 100, 255),   # Electric Royal Blue
                (0, 220, 255),   # Bright Cyan
                (0, 255, 100),   # Acid Green
                (255, 200, 0),   # Gold
                (255, 255, 255)  # Pure White Strobe
            ]
        },
        'strobe': {'mode': 'blackout_strobe'},
        'fire':   {'mode': 'flicker', 'palette': [(255, 60, 0), (255, 150, 0), (255, 220, 80)]},
        'ocean':  {'mode': 'wave',    'palette': [(0, 80, 180), (0, 200, 200), (220, 255, 255)]},
        'sesh': {
            'mode': 'flow',
            'palette': [
                (110, 20, 220),  # Deep Cyber Violet
                (20, 70, 240),   # Royal Blue
                (0, 210, 210),   # Electric Teal
                (20, 190, 80),   # Emerald Green
                (245, 140, 30),  # Warm Sunset Amber
                (230, 40, 90)    # Hot Coral / Magenta
            ],
            'min_brightness_cap': 12,
            'max_brightness_cap': 45
        },
    }

    def __init__(self, bulb_ip: str, source: str = 'system', preset: str = 'default'):
        self.bulb_ip = bulb_ip
        self.source = source if source in ('system', 'mic') else 'system'
        self.preset = preset if preset in self.PRESETS else 'default'
        self.running = False
        self.paused = False
        self.thread: Optional[threading.Thread] = None
        self.hue = 0.0
        self.brightness = 100
        self.custom_interval: Optional[float] = None
        self.sock: Optional[socket.socket] = None
        self.last_sent_rgb: Optional[Tuple[int, int, int]] = None
        self.last_sent_brightness: Optional[int] = None
        self.current_volume: float = 0.0

        # Frequency bands and per-band smoothing states
        self.bands: Tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.bass_smooth = 0.0
        self.mid_smooth = 0.0
        self.high_smooth = 0.0

        # Multi-band onset, tempo prediction, and blackout strobe controllers
        self.onset = MultiBandOnsetDetector()
        self.tempo = TempoTracker()
        self.strobe = StrobeController()
        self.is_beat = False
        self.beat_kick = 0.0
        self.zero_fade = False
        self.dark_dim = 1
        self.strobe_dark = False
        self._last_frame_time = time.perf_counter()

        # Streaming DSP state
        self._ring = np.zeros(FFT_SIZE, dtype=np.float32)
        self._window = np.hanning(FFT_SIZE).astype(np.float32)
        self._freqs_cache = {}
        self._pending = np.empty(0, dtype=np.float32)
        self._silent_hops = 0
        self._held_silence = False
        self._pending_beat = False
        self._last_render = time.perf_counter()
        self._last_audio_time = time.perf_counter()
        self._vol_scale = 4.0

        # Theme engine states
        self.theme = 'rainbow'
        self._club_idx = 0
        self._fire_last_reroll = 0.0
        self._fire_current_flicker = (255, 100, 0)
        self._sesh_last_beat_time = 0.0
        self.waveform = np.zeros(64, dtype=np.float32)

    def set_bulb_ip(self, bulb_ip: str):
        self.bulb_ip = bulb_ip

    def get_telemetry(self) -> dict:
        return {
            'running': self.running and not self.paused,
            'bands': self.bands,
            'smooth': (self.bass_smooth, self.mid_smooth, self.high_smooth),
            'is_beat': self.is_beat,
            'volume': self.current_volume,
            'waveform': self.waveform.tolist() if isinstance(self.waveform, np.ndarray) else list(self.waveform),
            'theme': self.theme,
            'source': self.source,
            'rgb': self.last_sent_rgb or (120, 20, 240)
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
            self.thread.join(timeout=1.5)
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    def pause(self):
        self.paused = True
        self.is_beat = False

    def resume(self):
        self.paused = False

    def set_preset(self, preset: str):
        if preset in self.PRESETS:
            self.preset = preset

    def set_source(self, source: str):
        if source in ('system', 'mic'):
            self.source = source

    def set_theme(self, theme_name: str):
        if theme_name in self.THEMES:
            self.theme = theme_name
            self._club_idx = 0
            self._fire_last_reroll = 0.0
            self._sesh_last_beat_time = 0.0
            self.strobe.reset()
            self.strobe_dark = False
            self._held_silence = False
            self.last_sent_rgb = None
            self.last_sent_brightness = None

    def set_interval(self, interval_sec: float):
        self.custom_interval = max(0.005, min(0.5, interval_sec))

    def set_brightness(self, brightness: int):
        self.brightness = max(0, min(100, brightness))

    def _udp_rpc(self, method: str, timeout: float = 0.25) -> Optional[dict]:
        """Send a single UDP JSON-RPC query to the bulb and return its result dict."""
        if not self.bulb_ip:
            return None
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        try:
            s.sendto(json.dumps({"method": method, "params": {}}).encode('utf-8'), (self.bulb_ip, WIZ_PORT))
            data, _ = s.recvfrom(4096)
            return json.loads(data.decode('utf-8')).get('result')
        except Exception:
            return None
        finally:
            s.close()

    def _probe_bulb_capabilities(self):
        """Query bulb fade settings and minimum dim level for crisp strobe blackouts."""
        ucfg = self._udp_rpc("getUserConfig", timeout=0.25)
        if ucfg:
            try:
                fade_in = int(ucfg.get("fadeIn", 1000))
                fade_out = int(ucfg.get("fadeOut", 500))
                self.zero_fade = (fade_in <= 100 and fade_out <= 100)
            except (TypeError, ValueError):
                pass
        mcfg = self._udp_rpc("getModelConfig", timeout=0.25)
        if mcfg:
            try:
                min_dim = int(mcfg.get("minDimLevel", 1))
                self.dark_dim = max(1, min(10, min_dim))
            except (TypeError, ValueError):
                pass

    def _send_blackout(self, force: bool = False):
        if self.strobe_dark and not force:
            return
        self.strobe_dark = True
        self.last_sent_rgb = None
        self.last_sent_brightness = None
        if self.zero_fade:
            params = {"state": False}
        else:
            params = {"r": 1, "g": 0, "b": 1, "dimming": self.dark_dim}
        payload = json.dumps({"method": "setPilot", "params": params}).encode('utf-8')
        try:
            if self.sock is not None:
                self.sock.sendto(payload, (self.bulb_ip, WIZ_PORT))
        except Exception as e:
            logger.debug(f"UDP blackout send failed to {self.bulb_ip}: {e}")

    def _send_udp_rgb(self, r: int, g: int, b: int, brightness: int, force: bool = False):
        rgb = (max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b))))
        min_dim = self.dark_dim if self.theme == 'strobe' else 10
        dimming = max(min_dim, min(100, int(brightness)))
        was_dark = self.strobe_dark
        if (
            not force
            and not was_dark
            and self.last_sent_rgb is not None
            and self.last_sent_brightness == dimming
            and sum(abs(a - c) for a, c in zip(rgb, self.last_sent_rgb)) < 4
        ):
            return
        self.strobe_dark = False
        self.last_sent_rgb = rgb
        self.last_sent_brightness = dimming
        params = color_corrector.to_pilot_params(rgb[0], rgb[1], rgb[2], dimming)
        if was_dark and self.zero_fade:
            params["state"] = True
        payload = json.dumps({"method": "setPilot", "params": params}).encode('utf-8')
        try:
            if self.sock is not None:
                self.sock.sendto(payload, (self.bulb_ip, WIZ_PORT))
        except Exception as e:
            logger.debug(f"UDP send failed to {self.bulb_ip}: {e}")

    def _get_freqs(self, rate: int) -> np.ndarray:
        freqs = self._freqs_cache.get(rate)
        if freqs is None:
            freqs = np.fft.rfftfreq(FFT_SIZE, 1.0 / rate)
            self._freqs_cache[rate] = freqs
        return freqs

    def _enter_silence(self):
        if self._held_silence and not (self.theme == 'strobe' and not self.strobe_dark):
            return
        self._held_silence = True
        self.is_beat = False
        self._pending_beat = False
        self.waveform = np.zeros(64, dtype=np.float32)
        self.onset.reset()
        if self.theme == 'strobe':
            self.tempo.reset()
            self.strobe.reset()
            self._send_blackout(force=True)
        else:
            rgb = self.last_sent_rgb or (120, 20, 240)
            dim = max(10, int(self.brightness * 0.28))
            self._send_udp_rgb(rgb[0], rgb[1], rgb[2], dim, force=True)

    def _check_idle(self):
        if time.perf_counter() - self._last_audio_time > IDLE_TIMEOUT:
            self._enter_silence()

    def _feed(self, samples: np.ndarray, rate: int):
        if samples is None or samples.size == 0:
            return
        flat = np.asarray(samples, dtype=np.float32).ravel()
        if self._pending.size == 0:
            self._pending = flat
        else:
            self._pending = np.concatenate((self._pending, flat))

        if self._pending.size > BACKLOG_MAX_HOPS * BUFFER_SIZE:
            self._pending = self._pending[-BUFFER_SIZE:]

        while self._pending.size >= BUFFER_SIZE:
            hop = self._pending[:BUFFER_SIZE]
            self._pending = self._pending[BUFFER_SIZE:]
            if self.paused:
                self.is_beat = False
                continue
            self._process_hop(hop, rate)

    def _process_hop(self, hop: np.ndarray, rate: int):
        now = time.perf_counter()
        self._last_audio_time = now
        self._ring = np.roll(self._ring, -BUFFER_SIZE)
        self._ring[-BUFFER_SIZE:] = hop
        self.waveform = hop[::8][:64]

        rms = float(np.sqrt(np.mean(hop ** 2)))
        if rms < SILENCE_RMS:
            self._silent_hops += 1
            self.current_volume *= 0.85
            self.bass_smooth *= 0.85
            self.mid_smooth *= 0.85
            self.high_smooth *= 0.85
            self.is_beat = False
            if self._silent_hops > SILENCE_HOPS:
                self._enter_silence()
                return
        else:
            self._silent_hops = 0
            self._held_silence = False

        config = self.PRESETS.get(self.preset, self.PRESETS['default'])
        freqs = self._get_freqs(rate)

        if float(np.max(np.abs(self._ring))) < 1e-5:
            fft_mag = None
            bass, mid, high = 0.0, 0.0, 0.0
        else:
            fft_mag = np.abs(np.fft.rfft(self._ring * self._window))
            bass_raw = float(fft_mag[(freqs >= 20) & (freqs < 250)].mean())
            mid_raw = float(fft_mag[(freqs >= 250) & (freqs < 2000)].mean())
            high_raw = float(fft_mag[(freqs >= 2000) & (freqs < 8000)].mean())
            total = bass_raw + mid_raw + high_raw + 1e-9
            bass, mid, high = bass_raw / total, mid_raw / total, high_raw / total

        self.bands = (bass, mid, high)
        self.bass_smooth += config['alpha_bass'] * (bass - self.bass_smooth)
        self.mid_smooth += config['alpha_mid'] * (mid - self.mid_smooth)
        self.high_smooth += config['alpha_high'] * (high - self.high_smooth)

        evt = self.onset.process(fft_mag, freqs, rms, now) if fft_mag is not None else None
        if evt is not None and evt.band == "kick":
            self.tempo.on_kick(now, evt.strength)

        if self.theme == 'strobe':
            if evt is not None:
                self.strobe.trigger(evt.band, evt.strength, now)
                self._pending_beat = True
            else:
                pred = self.tempo.check_predicted_beat(now, lead_sec=0.040)
                if pred is not None:
                    self.strobe.trigger("predicted", pred, now)
                    self._pending_beat = True
        else:
            if evt is not None:
                self._pending_beat = True
                self.beat_kick = max(self.beat_kick, evt.strength)

        target_vol = min(1.0, rms * config['sens'] * self._vol_scale)
        self.current_volume += config['alpha_bass'] * (target_vol - self.current_volume)

        self._maybe_render(now)

    def _maybe_render(self, now: float):
        config = self.PRESETS.get(self.preset, self.PRESETS['default'])
        interval = self.custom_interval if self.custom_interval is not None else config['interval']
        dt = now - self._last_render
        if dt >= interval or (self._pending_beat and dt >= 0.012):
            self.is_beat = self._pending_beat
            self._process_frame(config, self.current_volume)
            self._pending_beat = False
            self._last_render = now

    def _mode_bass_strobe(self, palette, min_b, max_b):
        if self.is_beat:
            self._club_idx = (self._club_idx + 1) % len(palette)

        r, g, b = palette[self._club_idx]
        calc_brightness = min_b + self.bass_smooth * (max_b - min_b)
        if self.is_beat:
            calc_brightness = min(100.0, calc_brightness * 1.3)
        return (r, g, b), calc_brightness

    def _mode_flicker(self, palette, min_b, max_b, now):
        if now - self._fire_last_reroll > 0.1:
            base = random.choice(palette)
            flick_factor = random.uniform(0.65, 1.0)
            self._fire_current_flicker = tuple(int(c * flick_factor) for c in base)
            self._fire_last_reroll = now

        r, g, b = self._fire_current_flicker
        calc_brightness = min_b + (0.5 + self.bass_smooth * 0.5) * (max_b - min_b)
        return (r, g, b), calc_brightness

    def _mode_wave(self, palette, min_b, max_b, current_volume, dt_scale):
        base, peak, sparkle = palette
        self.hue = (self.hue + 0.004 * dt_scale) % 1.0
        t = (math.sin(self.hue * 2 * math.pi) + 1) / 2.0

        r = base[0] + (peak[0] - base[0]) * t
        g = base[1] + (peak[1] - base[1]) * t
        b = base[2] + (peak[2] - base[2]) * t

        if self.high_smooth > 0.35:
            blend = min(1.0, (self.high_smooth - 0.35) * 2.5)
            r += (sparkle[0] - r) * blend
            g += (sparkle[1] - g) * blend
            b += (sparkle[2] - b) * blend

        calc_brightness = min_b + current_volume * 0.4 * (max_b - min_b)
        return (int(r), int(g), int(b)), calc_brightness

    def _mode_flow(self, palette, min_b_cap, max_b_cap, dt_scale, now):
        n = len(palette)
        self.hue = (self.hue + 0.006 * dt_scale) % 1.0
        scaled_hue = self.hue * n
        idx1 = int(scaled_hue) % n
        idx2 = (idx1 + 1) % n
        t = scaled_hue - int(scaled_hue)

        smooth_t = (1.0 - math.cos(t * math.pi)) / 2.0
        c1, c2 = palette[idx1], palette[idx2]
        r = c1[0] + (c2[0] - c1[0]) * smooth_t
        g = c1[1] + (c2[1] - c1[1]) * smooth_t
        b = c1[2] + (c2[2] - c1[2]) * smooth_t

        calc_brightness = min_b_cap + self.mid_smooth * 0.25 * (max_b_cap - min_b_cap)
        if self.is_beat:
            self._sesh_last_beat_time = now
        pulse = max(0.0, 1.0 - (now - self._sesh_last_beat_time) / 0.3)
        calc_brightness += pulse * 6.0

        return (int(r), int(g), int(b)), min(100.0, calc_brightness)

    def _render_theme(self, config: dict, current_volume: float, dt_scale: float, now: float) -> Tuple[Tuple[int, int, int], float]:
        theme = self.THEMES.get(self.theme, self.THEMES['rainbow'])
        mode = theme['mode']
        min_b, max_b = config['min_b'], config['max_b']

        if mode == 'bass_strobe':
            return self._mode_bass_strobe(theme['palette'], min_b, max_b)
        if mode == 'flicker':
            return self._mode_flicker(theme['palette'], min_b, max_b, now)
        if mode == 'wave':
            return self._mode_wave(theme['palette'], min_b, max_b, current_volume, dt_scale)
        if mode == 'flow':
            return self._mode_flow(theme['palette'], theme['min_brightness_cap'], theme['max_brightness_cap'], dt_scale, now)

        self.hue = (self.hue + 0.08 * current_volume * dt_scale) % 1.0
        r, g, b = colorsys.hsv_to_rgb(self.hue, 1.0, 1.0)
        rgb = (int(r * 255), int(g * 255), int(b * 255))
        calc_brightness = min_b + current_volume * (max_b - min_b)
        return rgb, calc_brightness

    def _process_frame(self, config: dict, current_volume: float):
        now = time.perf_counter()
        dt = max(0.001, now - self._last_frame_time)
        self._last_frame_time = now
        dt_scale = min(3.0, max(0.2, dt / 0.05))

        if self.paused:
            self.is_beat = False
            return

        theme = self.THEMES.get(self.theme, self.THEMES['rainbow'])
        if theme['mode'] == 'blackout_strobe':
            action, rgb, dim = self.strobe.render(now, max(10, self.brightness), self.zero_fade, self.dark_dim)
            if action == "rgb" and rgb is not None:
                self._send_udp_rgb(rgb[0], rgb[1], rgb[2], dim, force=self.is_beat)
            else:
                self._send_blackout()
            self.beat_kick = max(0.0, self.beat_kick - dt / 0.18)
            return

        rgb, raw_brightness = self._render_theme(config, current_volume, dt_scale, now)
        if theme['mode'] in ('cycle', 'bass_strobe', 'flicker', 'wave'):
            raw_brightness = min(100.0, raw_brightness + self.beat_kick * 35.0)
        self.beat_kick = max(0.0, self.beat_kick - dt / 0.18)

        calc_brightness = int(raw_brightness * (self.brightness / 100.0))
        calc_brightness = max(0, min(100, calc_brightness))
        self._send_udp_rgb(rgb[0], rgb[1], rgb[2], calc_brightness)

    def _reset_dsp_state(self):
        self.onset.reset()
        self.tempo.reset()
        self.strobe.reset()
        self.strobe_dark = False
        self.beat_kick = 0.0
        self._ring.fill(0.0)
        self._pending = np.empty(0, dtype=np.float32)
        self._silent_hops = 0
        self._held_silence = False
        self._pending_beat = False
        now = time.perf_counter()
        self._last_frame_time = now
        self._last_render = now
        self._last_audio_time = now

    def _run_loop(self):
        self._reset_dsp_state()
        threading.Thread(target=self._probe_bulb_capabilities, daemon=True).start()

        if self.source == 'system' and HAS_WASAPI:
            self._run_wasapi_loopback()
        elif sys.platform.startswith('linux') and shutil.which('parec') and shutil.which('pactl'):
            self._run_parec_loop()
        elif self.source == 'system':
            self._run_sounddevice_system()
        else:
            self._run_sounddevice_stream(device_index=None)

    def _resolve_parec_device(self) -> str:
        if self.source == 'mic':
            return '@DEFAULT_SOURCE@'
        try:
            sink = subprocess.check_output(['pactl', 'get-default-sink'], text=True, timeout=0.8).strip()
            if sink:
                return f"{sink}.monitor"
        except Exception:
            pass
        return '@DEFAULT_MONITOR@'

    def _terminate_proc(self, proc):
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=0.3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _spawn_parec(self, device: str):
        return subprocess.Popen(
            [
                'parec',
                '--latency-msec=12',
                '--format=float32le',
                f'--rate={SAMPLE_RATE_DEFAULT}',
                '--channels=1',
                '-d',
                device,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    def _run_parec_loop(self):
        """Low-latency non-blocking PulseAudio/PipeWire capture via parec on Linux."""
        self._vol_scale = 4.0
        proc = None
        cur_dev = self._resolve_parec_device()
        last_dev_check = time.perf_counter()
        byte_buf = bytearray()

        try:
            proc = self._spawn_parec(cur_dev)
            while self.running:
                if proc is None or proc.poll() is not None or proc.stdout is None:
                    self._check_idle()
                    time.sleep(0.2)
                    if not self.running:
                        break
                    cur_dev = self._resolve_parec_device()
                    byte_buf.clear()
                    proc = self._spawn_parec(cur_dev)
                    continue

                fd = proc.stdout.fileno()
                rlist, _, _ = select.select([fd], [], [], 0.05)
                now = time.perf_counter()

                if not rlist:
                    self._check_idle()
                    if now - last_dev_check >= 2.0 and self.source == 'system':
                        last_dev_check = now
                        want_dev = self._resolve_parec_device()
                        if want_dev != cur_dev:
                            self._terminate_proc(proc)
                            cur_dev = want_dev
                            byte_buf.clear()
                            proc = self._spawn_parec(cur_dev)
                    continue

                chunk = os.read(fd, 65536)
                if not chunk:
                    self._terminate_proc(proc)
                    proc = None
                    continue

                byte_buf.extend(chunk)
                usable = len(byte_buf) - (len(byte_buf) % 4)
                if usable > 0:
                    samples = np.frombuffer(memoryview(byte_buf)[:usable], dtype=np.float32).copy()
                    del byte_buf[:usable]
                    self._feed(samples, SAMPLE_RATE_DEFAULT)

                if now - last_dev_check >= 2.0 and self.source == 'system':
                    last_dev_check = now
                    want_dev = self._resolve_parec_device()
                    if want_dev != cur_dev:
                        self._terminate_proc(proc)
                        cur_dev = want_dev
                        byte_buf.clear()
                        proc = self._spawn_parec(cur_dev)
        except Exception as e:
            logger.error(f"parec stream error: {e}")
        finally:
            self._terminate_proc(proc)

    def _run_wasapi_loopback(self):
        self._vol_scale = 5.0
        pa = pyaudio.PyAudio()
        stream = None
        try:
            wasapi_info = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_speakers = pa.get_device_info_by_index(wasapi_info['defaultOutputDevice'])
            if not default_speakers['isLoopbackDevice']:
                for loopback in pa.get_loopback_device_info_generator():
                    if default_speakers['name'] in loopback['name']:
                        default_speakers = loopback
                        break

            channels = int(default_speakers['maxInputChannels'])
            sample_rate = int(default_speakers['defaultSampleRate'])
            stream = pa.open(
                format=pyaudio.paInt16,
                channels=channels,
                rate=sample_rate,
                input=True,
                input_device_index=default_speakers['index'],
                frames_per_buffer=BUFFER_SIZE
            )

            self.current_volume = 0.0

            while self.running:
                try:
                    avail = stream.get_read_available()
                    if avail < BUFFER_SIZE:
                        time.sleep(0.003)
                        self._check_idle()
                        continue

                    data = stream.read(avail, exception_on_overflow=False)
                    raw_samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                    if channels > 1 and len(raw_samples) % channels == 0:
                        samples = raw_samples.reshape(-1, channels).mean(axis=1)
                    else:
                        samples = raw_samples

                    self._feed(samples, sample_rate)
                except Exception as e:
                    logger.warning(f"WASAPI loopback frame error: {e}")
                    self.is_beat = False
                    time.sleep(0.01)

        except Exception as e:
            logger.error(f"WASAPI loopback error: {e}")
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            try:
                pa.terminate()
            except Exception:
                pass

    def _run_sounddevice_system(self):
        """macOS/Linux system audio loopback capture (auto-detects Background Music or BlackHole)."""
        if sd is None:
            logger.error("SoundDevice/PortAudio unavailable on this system; install portaudio or pipewire-pulse (parec).")
            return
        target_device = None
        try:
            devices = sd.query_devices()
            priority_names = ["background music", "blackhole", "soundflower", "loopback"]
            for target_name in priority_names:
                for idx, dev in enumerate(devices):
                    if dev['max_input_channels'] > 0 and target_name in dev['name'].lower():
                        target_device = idx
                        logger.info(f"Auto-selected audio loopback device: {dev['name']} (index {idx})")
                        break
                if target_device is not None:
                    break
        except Exception as e:
            logger.debug(f"Device query notice: {e}")

        self._run_sounddevice_stream(device_index=target_device)

    def _run_sounddevice_mic(self):
        self._run_sounddevice_stream(device_index=None)

    def _run_sounddevice_stream(self, device_index: Optional[int] = None):
        if sd is None:
            logger.error("SoundDevice/PortAudio unavailable on this system.")
            return
        self._vol_scale = 4.0
        chunks = collections.deque(maxlen=32)
        lock = threading.Lock()

        def callback(indata, frames, time_info, status):
            if status:
                logger.debug(f"SoundDevice status: {status}")
            mono = indata.mean(axis=1) if indata.ndim > 1 else indata.flatten()
            with lock:
                chunks.append(mono.astype(np.float32).copy())

        for sample_rate in (SAMPLE_RATE_DEFAULT, 44100):
            try:
                with sd.InputStream(device=device_index, callback=callback, channels=1, samplerate=sample_rate, blocksize=BUFFER_SIZE):
                    while self.running:
                        drained = []
                        with lock:
                            while chunks:
                                drained.append(chunks.popleft())

                        if not drained:
                            time.sleep(0.003)
                            self._check_idle()
                            continue

                        samples = drained[0] if len(drained) == 1 else np.concatenate(drained)
                        self._feed(samples, sample_rate)
                return
            except Exception as e:
                if sample_rate == SAMPLE_RATE_DEFAULT:
                    logger.debug(f"SoundDevice 48kHz failed, retrying 44.1kHz: {e}")
                    continue
                logger.error(f"SoundDevice Stream error: {e}")
