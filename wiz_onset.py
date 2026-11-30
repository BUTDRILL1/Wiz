#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 isle-xfce contributors
"""
Multi-Band Median/MAD Onset Detector for WiZ audio sync.
"""

from dataclasses import dataclass
from collections import deque
import numpy as np

@dataclass
class OnsetEvent:
    band: str  # "kick" | "snare" | "hat"
    strength: float  # 0.0..1.0
    time: float

class MultiBandOnsetDetector:
    def __init__(self):
        self.prev = {}
        self.hist = {
            "kick": deque(maxlen=112),
            "snare": deque(maxlen=112),
            "hat": deque(maxlen=112)
        }
        self.last_band_time = {"kick": 0.0, "snare": 0.0, "hat": 0.0}
        self.last_global_time = 0.0
        self.mask_cache = {}

        # Band specs: (low_hz, high_hz, threshold, refractory, priority, min_flux, min_scale)
        self.bands = {
            "kick": (40, 160, 2.1, 0.105, 3, 0.25, 0.15),
            "snare": (180, 2500, 2.5, 0.095, 2, 0.80, 0.40),
            "hat": (4500, 12000, 2.9, 0.085, 1, 1.20, 0.60),
        }

    def _get_mask(self, freqs: np.ndarray, low: float, high: float) -> np.ndarray:
        key = (len(freqs), float(freqs[-1]) if len(freqs) > 0 else 0.0, low, high)
        if key not in self.mask_cache:
            self.mask_cache[key] = (freqs >= low) & (freqs < high)
        return self.mask_cache[key]

    def reset(self):
        self.prev.clear()
        for h in self.hist.values():
            h.clear()
        self.last_band_time = {"kick": 0.0, "snare": 0.0, "hat": 0.0}
        self.last_global_time = 0.0

    def process(self, fft_mag: np.ndarray, freqs: np.ndarray, rms: float, now: float) -> OnsetEvent | None:
        if rms < 0.003:
            self.prev.clear()
            return None

        triggered_candidates = []

        for band, (low, high, thresh, refractory, priority, min_flux, min_scale) in self.bands.items():
            mask = self._get_mask(freqs, low, high)
            cur = np.log1p(fft_mag[mask] * 4.0)

            if band not in self.prev or self.prev[band].shape != cur.shape:
                flux = 0.0
            else:
                flux = float(np.maximum(0.0, cur - self.prev[band]).sum())

            self.prev[band] = cur

            h = self.hist[band]
            len_before = len(h)

            med = 0.0
            mad = 0.0
            z = 0.0

            if len_before >= 16:
                arr = np.array(h, dtype=np.float64)
                med = float(np.median(arr))
                mad = float(np.median(np.abs(arr - med)))
                z = (flux - med) / max(1.4826 * mad, min_scale)

            # Append flux AFTER scoring
            h.append(flux)

            # Check trigger conditions
            if (
                len_before >= 16
                and flux >= min_flux
                and flux > med * 1.15
                and z >= thresh
                and (now - self.last_band_time[band]) >= refractory
            ):
                strength = max(0.20, min(1.0, 0.25 + (z - thresh) / 8.0))
                triggered_candidates.append((priority, band, strength))

        if not triggered_candidates:
            return None

        # Global inter-onset gap check
        if (now - self.last_global_time) < 0.085:
            return None

        # Pick highest priority
        triggered_candidates.sort(key=lambda x: x[0], reverse=True)
        _, best_band, best_strength = triggered_candidates[0]

        self.last_band_time[best_band] = now
        self.last_global_time = now

        return OnsetEvent(band=best_band, strength=float(best_strength), time=now)


if __name__ == "__main__":
    # Self-tests
    detector = MultiBandOnsetDetector()
    freqs = np.linspace(0, 12000, 512)

    # (a) Feed 2s of steady low background + 2 massive kicks followed by a medium kick
    dt = 0.0106
    now = 0.0
    kick_events = []

    # Background (steady low noise)
    np.random.seed(42)
    for _ in range(int(2.0 / dt)):
        fft_mag = np.random.exponential(scale=0.01, size=512)
        fft_mag[freqs < 160] += 0.05
        event = detector.process(fft_mag, freqs, rms=0.01, now=now)
        if event and event.band == "kick":
            kick_events.append(event)
        now += dt

    # Massive kick 1
    fft_mag = np.random.exponential(scale=0.01, size=512)
    fft_mag[(freqs >= 40) & (freqs < 160)] += 5.0
    ev1 = detector.process(fft_mag, freqs, rms=0.05, now=now)
    if ev1 and ev1.band == "kick":
        kick_events.append(ev1)
    now += dt

    # Wait a bit
    for _ in range(15):
        fft_mag = np.random.exponential(scale=0.01, size=512)
        detector.process(fft_mag, freqs, rms=0.01, now=now)
        now += dt

    # Massive kick 2
    fft_mag = np.random.exponential(scale=0.01, size=512)
    fft_mag[(freqs >= 40) & (freqs < 160)] += 5.0
    ev2 = detector.process(fft_mag, freqs, rms=0.05, now=now)
    if ev2 and ev2.band == "kick":
        kick_events.append(ev2)
    now += dt

    for _ in range(15):
        fft_mag = np.random.exponential(scale=0.01, size=512)
        detector.process(fft_mag, freqs, rms=0.01, now=now)
        now += dt

    # Medium kick (~40% amplitude)
    fft_mag = np.random.exponential(scale=0.01, size=512)
    fft_mag[(freqs >= 40) & (freqs < 160)] += 2.0
    ev_med = detector.process(fft_mag, freqs, rms=0.03, now=now)
    medium_triggered = ev_med is not None and ev_med.band == "kick"

    assert ev_med is not None, "Medium kick failed to trigger!"

    # (b) Snare burst & Hi-hat burst
    detector.reset()
    now = 0.0
    # Feed baseline for history
    for _ in range(20):
        detector.process(np.random.exponential(scale=0.01, size=512), freqs, rms=0.01, now=now)
        now += dt

    # Snare burst (500-1200 Hz)
    fft_snare = np.random.exponential(scale=0.01, size=512)
    fft_snare[(freqs >= 500) & (freqs < 1200)] += 6.0
    ev_snare = detector.process(fft_snare, freqs, rms=0.04, now=now)
    assert ev_snare is not None and ev_snare.band == "snare", f"Snare failed: {ev_snare}"
    now += 0.2

    # Hi-hat burst (7000-10000 Hz)
    fft_hat = np.random.exponential(scale=0.01, size=512)
    fft_hat[(freqs >= 7000) & (freqs < 10000)] += 6.0
    ev_hat = detector.process(fft_hat, freqs, rms=0.04, now=now)
    assert ev_hat is not None and ev_hat.band == "hat", f"Hat failed: {ev_hat}"

    # (d) Silence test
    detector.reset()
    ev_silence1 = detector.process(np.zeros(512), freqs, rms=0.0005, now=1.0)
    ev_silence2 = detector.process(np.ones(512) * 10.0, freqs, rms=0.0001, now=1.1)
    assert ev_silence1 is None, "Silence triggered!"
    assert ev_silence2 is None, "Silence triggered with high magnitudes!"

    print("WIZ_ONSET_OK")
