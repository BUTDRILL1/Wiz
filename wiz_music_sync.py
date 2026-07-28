#!/usr/bin/env python3
"""Ultra-low latency audio-reactive music synchronization engine for WiZ smart bulbs."""

import colorsys
import json
import socket
import threading
import time
from typing import Optional, Tuple
import numpy as np
import pyaudiowpatch as pyaudio
import sounddevice as sd
from pywizlight.utils import percent_to_hex


class WizMusicSync:
    PRESETS = {
        'high': {'interval': 0.02, 'alpha': 0.85, 'min_b': 20, 'max_b': 100, 'sens': 2.5},
        'low': {'interval': 0.15, 'alpha': 0.15, 'min_b': 35, 'max_b': 80, 'sens': 1.2},
        'default': {'interval': 0.05, 'alpha': 0.40, 'min_b': 30, 'max_b': 100, 'sens': 1.8}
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
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.last_sent_rgb: Optional[Tuple[int, int, int]] = None
        self.last_sent_brightness: Optional[int] = None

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

    def set_source(self, source: str):
        if source in ('system', 'mic'):
            self.source = source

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

    def _run_loop(self):
        if self.source == 'system':
            self._run_wasapi_loopback()
        else:
            self._run_sounddevice_mic()

    def _run_wasapi_loopback(self):
        pa = pyaudio.PyAudio()
        try:
            wasapi_info = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_speakers = pa.get_device_info_by_index(wasapi_info['defaultOutputDevice'])
            if not default_speakers['isLoopbackDevice']:
                for loopback in pa.get_loopback_device_info_generator():
                    if default_speakers['name'] in loopback['name']:
                        default_speakers = loopback
                        break
            
            stream = pa.open(
                format=pyaudio.paInt16,
                channels=default_speakers['maxInputChannels'],
                rate=int(default_speakers['defaultSampleRate']),
                input=True,
                input_device_index=default_speakers['index'],
                frames_per_buffer=256
            )

            current_volume = 0.0

            while self.running:
                t_start = time.perf_counter()
                config = self.PRESETS.get(self.preset, self.PRESETS['default'])
                interval = self.custom_interval if self.custom_interval is not None else config['interval']
                alpha = config['alpha']
                min_b = config['min_b']
                max_b = config['max_b']
                sens = config['sens']

                try:
                    data = stream.read(256, exception_on_overflow=False)
                    samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
                    rms = np.sqrt(np.mean(samples ** 2)) / 32768.0
                    
                    target_vol = min(1.0, rms * sens * 5.0)
                    current_volume = current_volume + alpha * (target_vol - current_volume)

                    if not self.paused:
                        self.hue = (self.hue + 0.08 * current_volume) % 1.0
                        r, g, b = colorsys.hsv_to_rgb(self.hue, 1.0, 1.0)
                        rgb = (int(r * 255), int(g * 255), int(b * 255))
                        
                        user_scale = self.brightness / 100.0
                        calc_brightness = int((min_b + current_volume * (max_b - min_b)) * user_scale)

                        if self.last_sent_rgb is None or self.last_sent_brightness != calc_brightness or \
                           sum(abs(a - b) for a, b in zip(rgb, self.last_sent_rgb)) >= 4:
                            self._send_udp_rgb(rgb[0], rgb[1], rgb[2], calc_brightness)
                            self.last_sent_rgb = rgb
                            self.last_sent_brightness = calc_brightness

                except Exception:
                    pass

                elapsed = time.perf_counter() - t_start
                sleep_time = max(0.001, interval - elapsed)
                time.sleep(sleep_time)

            stream.stop_stream()
            stream.close()
        except Exception:
            pass
        finally:
            pa.terminate()

    def _run_sounddevice_mic(self):
        current_volume = 0.0

        def callback(indata, frames, time_info, status):
            nonlocal current_volume
            rms = np.sqrt(np.mean(indata ** 2))
            current_volume = min(1.0, rms * 8.0)

        try:
            with sd.InputStream(callback=callback, channels=1, samplerate=44100, blocksize=256):
                smoothed_vol = 0.0
                while self.running:
                    t_start = time.perf_counter()
                    config = self.PRESETS.get(self.preset, self.PRESETS['default'])
                    interval = self.custom_interval if self.custom_interval is not None else config['interval']
                    alpha = config['alpha']
                    min_b = config['min_b']
                    max_b = config['max_b']

                    smoothed_vol = smoothed_vol + alpha * (current_volume - smoothed_vol)

                    if not self.paused:
                        try:
                            self.hue = (self.hue + 0.08 * smoothed_vol) % 1.0
                            r, g, b = colorsys.hsv_to_rgb(self.hue, 1.0, 1.0)
                            rgb = (int(r * 255), int(g * 255), int(b * 255))
                            
                            user_scale = self.brightness / 100.0
                            calc_brightness = int((min_b + smoothed_vol * (max_b - min_b)) * user_scale)

                            if self.last_sent_rgb is None or self.last_sent_brightness != calc_brightness or \
                               sum(abs(a - b) for a, b in zip(rgb, self.last_sent_rgb)) >= 4:
                                self._send_udp_rgb(rgb[0], rgb[1], rgb[2], calc_brightness)
                                self.last_sent_rgb = rgb
                                self.last_sent_brightness = calc_brightness
                        except Exception:
                            pass

                    elapsed = time.perf_counter() - t_start
                    sleep_time = max(0.001, interval - elapsed)
                    time.sleep(sleep_time)
        except Exception:
            pass
