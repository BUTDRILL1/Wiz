#!/usr/bin/env python3
"""Ultra-low latency audio-reactive music synchronization engine for WiZ smart bulbs."""

import collections
import colorsys
import json
import logging
import math
import random
import socket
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

import sounddevice as sd

logger = logging.getLogger("WizMusicSync")
BUFFER_SIZE = 512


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
        'club':    {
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
        'fire':    {'mode': 'flicker',     'palette': [(255, 60, 0), (255, 150, 0), (255, 220, 80)]},
        'ocean':   {'mode': 'wave',        'palette': [(0, 80, 180), (0, 200, 200), (220, 255, 255)]},
        'sesh':    {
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

        # Frequency bands and per-band smoothing states (A1 & A4)
        self.bands: Tuple[float, float, float] = (0.0, 0.0, 0.0)  # (bass, mid, high)
        self.bass_smooth = 0.0
        self.mid_smooth = 0.0
        self.high_smooth = 0.0

        # Beat detection state (A3)
        self.beat_energy_history = collections.deque(maxlen=43)  # ~1s at 23ms interval
        self.last_beat_time = 0.0
        self.BEAT_REFRACTORY_SEC = 0.15
        self.is_beat = False

        # Theme engine states (Phase B)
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
            self.thread.join(timeout=1.0)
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

    def set_interval(self, interval_sec: float):
        self.custom_interval = max(0.005, min(0.5, interval_sec))

    def set_brightness(self, brightness: int):
        self.brightness = max(0, min(100, brightness))

    def _send_udp_rgb(self, r: int, g: int, b: int, brightness: int):
        dimming = max(10, min(100, int(brightness)))
        payload = json.dumps({
            "method": "setPilot",
            "params": {"r": r, "g": g, "b": b, "dimming": dimming}
        }).encode('utf-8')
        try:
            self.sock.sendto(payload, (self.bulb_ip, 38899))
        except Exception as e:
            logger.debug(f"UDP send failed to {self.bulb_ip}: {e}")

    def _compute_bands(self, samples: np.ndarray, rate: int) -> Tuple[float, float, float]:
        if samples.size == 0 or float(np.max(np.abs(samples))) < 1e-6:
            return 0.0, 0.0, 0.0
        fft_mag = np.abs(np.fft.rfft(samples))
        freqs = np.fft.rfftfreq(len(samples), 1.0 / rate)

        bass = float(fft_mag[(freqs >= 20) & (freqs < 250)].mean()) if fft_mag.size else 0.0
        mid = float(fft_mag[(freqs >= 250) & (freqs < 2000)].mean()) if fft_mag.size else 0.0
        high = float(fft_mag[(freqs >= 2000) & (freqs < 8000)].mean()) if fft_mag.size else 0.0

        total = bass + mid + high + 1e-9
        return bass / total, mid / total, high / total

    def _detect_beat(self, bass_energy: float, rms: float) -> bool:
        history = self.beat_energy_history
        if len(history) < 10:
            history.append(bass_energy)
            return False

        local_avg = sum(history) / len(history)
        variance = sum((x - local_avg) ** 2 for x in history) / len(history)
        threshold_c = -0.0025714 * variance + 1.5142857

        history.append(bass_energy)

        # Energy Gate: Do not detect beats if overall audio energy is below noise floor
        if rms < 0.015:
            return False

        now = time.perf_counter()
        if bass_energy > local_avg * threshold_c and (now - self.last_beat_time) > self.BEAT_REFRACTORY_SEC:
            self.last_beat_time = now
            return True
        return False

    def _mode_bass_strobe(self, palette, min_b, max_b):
        if self.is_beat:
            self._club_idx = (self._club_idx + 1) % len(palette)

        r, g, b = palette[self._club_idx]
        calc_brightness = min_b + self.bass_smooth * (max_b - min_b)
        if self.is_beat:
            calc_brightness = min(100.0, calc_brightness * 1.3)
        return (r, g, b), calc_brightness

    def _mode_flicker(self, palette, min_b, max_b):
        now = time.perf_counter()
        if now - self._fire_last_reroll > 0.1:  # Cap reroll rate at ~10/sec
            base = random.choice(palette)
            flick_factor = random.uniform(0.65, 1.0)
            self._fire_current_flicker = tuple(int(c * flick_factor) for c in base)
            self._fire_last_reroll = now

        r, g, b = self._fire_current_flicker
        calc_brightness = min_b + (0.5 + self.bass_smooth * 0.5) * (max_b - min_b)
        return (r, g, b), calc_brightness

    def _mode_wave(self, palette, min_b, max_b, current_volume):
        base, peak, sparkle = palette
        self.hue = (self.hue + 0.004) % 1.0  # Autonomous cycle (~4 min loop)
        t = (math.sin(self.hue * 2 * math.pi) + 1) / 2.0

        r = base[0] + (peak[0] - base[0]) * t
        g = base[1] + (peak[1] - base[1]) * t
        b = base[2] + (peak[2] - base[2]) * t

        # High-frequency sparkle overlay
        if self.high_smooth > 0.35:
            blend = min(1.0, (self.high_smooth - 0.35) * 2.5)
            r = r + (sparkle[0] - r) * blend
            g = g + (sparkle[1] - g) * blend
            b = b + (sparkle[2] - b) * blend

        calc_brightness = min_b + current_volume * 0.4 * (max_b - min_b)
        return (int(r), int(g), int(b)), calc_brightness

    def _mode_flow(self, palette, min_b_cap, max_b_cap):
        n = len(palette)
        self.hue = (self.hue + 0.006) % 1.0  # Smooth visible ambient float (~50s full loop)
        scaled_hue = self.hue * n
        idx1 = int(scaled_hue) % n
        idx2 = (idx1 + 1) % n
        t = scaled_hue - int(scaled_hue)

        # Smooth cosine interpolation between key palette colors
        smooth_t = (1.0 - math.cos(t * math.pi)) / 2.0

        c1 = palette[idx1]
        c2 = palette[idx2]

        r = c1[0] + (c2[0] - c1[0]) * smooth_t
        g = c1[1] + (c2[1] - c1[1]) * smooth_t
        b = c1[2] + (c2[2] - c1[2]) * smooth_t

        calc_brightness = min_b_cap + self.mid_smooth * 0.25 * (max_b_cap - min_b_cap)

        # Beat pulse: brief brightness lift on each detected beat, 300ms linear decay
        if self.is_beat:
            self._sesh_last_beat_time = time.perf_counter()

        elapsed = time.perf_counter() - self._sesh_last_beat_time
        pulse = max(0.0, 1.0 - elapsed / 0.3)
        calc_brightness += pulse * 6.0

        return (int(r), int(g), int(b)), min(100.0, calc_brightness)

    def _render_theme(self, config: dict, current_volume: float) -> Tuple[Tuple[int, int, int], float]:
        theme = self.THEMES.get(self.theme, self.THEMES['rainbow'])
        mode = theme['mode']
        min_b, max_b = config['min_b'], config['max_b']

        if mode == 'bass_strobe':
            return self._mode_bass_strobe(theme['palette'], min_b, max_b)
        elif mode == 'flicker':
            return self._mode_flicker(theme['palette'], min_b, max_b)
        elif mode == 'wave':
            return self._mode_wave(theme['palette'], min_b, max_b, current_volume)
        elif mode == 'flow':
            return self._mode_flow(theme['palette'], theme['min_brightness_cap'], theme['max_brightness_cap'])
        else:  # 'cycle' - existing rainbow behavior
            self.hue = (self.hue + 0.08 * current_volume) % 1.0
            r, g, b = colorsys.hsv_to_rgb(self.hue, 1.0, 1.0)
            rgb = (int(r * 255), int(g * 255), int(b * 255))
            calc_brightness = min_b + current_volume * (max_b - min_b)
            return rgb, calc_brightness

    def _process_frame(self, config: dict, current_volume: float):
        if self.paused:
            self.is_beat = False
            return

        rgb, raw_brightness = self._render_theme(config, current_volume)
        calc_brightness = int(raw_brightness * (self.brightness / 100.0))
        calc_brightness = max(0, min(100, calc_brightness))

        if self.last_sent_rgb is None or self.last_sent_brightness != calc_brightness or \
           sum(abs(a - b) for a, b in zip(rgb, self.last_sent_rgb)) >= 4:
            self._send_udp_rgb(rgb[0], rgb[1], rgb[2], calc_brightness)
            self.last_sent_rgb = rgb
            self.last_sent_brightness = calc_brightness

    def _run_loop(self):
        if self.source == 'system' and HAS_WASAPI:
            self._run_wasapi_loopback()
        elif self.source == 'system':
            self._run_sounddevice_system()
        else:
            self._run_sounddevice_stream(device_index=None)

    def _run_wasapi_loopback(self):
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
                t_start = time.perf_counter()
                config = self.PRESETS.get(self.preset, self.PRESETS['default'])
                interval = self.custom_interval if self.custom_interval is not None else config['interval']
                sens = config['sens']

                try:
                    data = stream.read(BUFFER_SIZE, exception_on_overflow=False)
                    raw_samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0

                    if channels > 1 and len(raw_samples) % channels == 0:
                        samples = raw_samples.reshape(-1, channels).mean(axis=1)
                    else:
                        samples = raw_samples

                    rms = float(np.sqrt(np.mean(samples ** 2)))

                    stride = max(1, len(samples) // 64)
                    self.waveform = samples[::stride][:64]

                    bass, mid, high = self._compute_bands(samples, sample_rate)
                    self.bands = (bass, mid, high)

                    self.bass_smooth += config['alpha_bass'] * (bass - self.bass_smooth)
                    self.mid_smooth += config['alpha_mid'] * (mid - self.mid_smooth)
                    self.high_smooth += config['alpha_high'] * (high - self.high_smooth)

                    self.is_beat = self._detect_beat(bass, rms)

                    target_vol = min(1.0, rms * sens * 5.0)
                    self.current_volume = self.current_volume + config['alpha_bass'] * (target_vol - self.current_volume)

                    self._process_frame(config, self.current_volume)

                except Exception as e:
                    logger.warning(f"WASAPI loopback frame error: {e}")
                    self.is_beat = False

                elapsed = time.perf_counter() - t_start
                sleep_time = max(0.001, interval - elapsed)
                time.sleep(sleep_time)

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
        target_device = None
        try:
            devices = sd.query_devices()
            priority_names = ["background music", "blackhole", "soundflower", "loopback"]
            for target_name in priority_names:
                for idx, dev in enumerate(devices):
                    if dev['max_input_channels'] > 0 and target_name in dev['name'].lower():
                        target_device = idx
                        logger.info(f"Auto-selected macOS audio loopback device: {dev['name']} (index {idx})")
                        break
                if target_device is not None:
                    break
        except Exception as e:
            logger.debug(f"Device query notice: {e}")

        if target_device is not None:
            self._run_sounddevice_stream(device_index=target_device)
        else:
            logger.info("No virtual loopback device detected on macOS; streaming via default input.")
            self._run_sounddevice_stream(device_index=None)

    def _run_sounddevice_mic(self):
        self._run_sounddevice_stream(device_index=None)

    def _run_sounddevice_stream(self, device_index: Optional[int] = None):
        latest_samples: Optional[np.ndarray] = None
        lock = threading.Lock()

        def callback(indata, frames, time_info, status):
            nonlocal latest_samples
            if status:
                logger.debug(f"SoundDevice status: {status}")
            if indata.ndim > 1:
                mono = indata.mean(axis=1)
            else:
                mono = indata.flatten()
            with lock:
                latest_samples = mono.copy()

        try:
            sample_rate = 44100
            with sd.InputStream(device=device_index, callback=callback, channels=1, samplerate=sample_rate, blocksize=BUFFER_SIZE):
                current_volume = 0.0
                while self.running:
                    t_start = time.perf_counter()
                    config = self.PRESETS.get(self.preset, self.PRESETS['default'])
                    interval = self.custom_interval if self.custom_interval is not None else config['interval']
                    sens = config['sens']

                    samples = None
                    with lock:
                        if latest_samples is not None:
                            samples = latest_samples
                            latest_samples = None

                    if samples is not None and len(samples) > 0:
                        rms = float(np.sqrt(np.mean(samples ** 2)))
                        
                        stride = max(1, len(samples) // 64)
                        self.waveform = samples[::stride][:64]

                        bass, mid, high = self._compute_bands(samples, sample_rate)
                        self.bands = (bass, mid, high)

                        self.bass_smooth += config['alpha_bass'] * (bass - self.bass_smooth)
                        self.mid_smooth += config['alpha_mid'] * (mid - self.mid_smooth)
                        self.high_smooth += config['alpha_high'] * (high - self.high_smooth)

                        self.is_beat = self._detect_beat(bass, rms)

                        target_vol = min(1.0, rms * sens * 4.0)
                        current_volume = current_volume + config['alpha_bass'] * (target_vol - current_volume)

                    # B0: Single per-frame color & theme processing call
                    self._process_frame(config, current_volume)

                    elapsed = time.perf_counter() - t_start
                    sleep_time = max(0.001, interval - elapsed)
                    time.sleep(sleep_time)
        except Exception as e:
            logger.error(f"SoundDevice Stream error: {e}")
