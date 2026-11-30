#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Proportional Flash Envelope & Sound-Mapped Club Colors controller for WiZ strobe lights.
"""

import math
import sys

BAND_PALETTES = {
    "kick": [(255, 0, 35), (255, 0, 140), (150, 0, 255), (255, 55, 0)],
    "snare": [(255, 255, 255), (0, 230, 255), (80, 255, 40)],
    "hat": [(0, 100, 255), (120, 220, 255), (120, 40, 255)],
    "predicted": [(255, 0, 35), (255, 0, 140), (150, 0, 255), (255, 55, 0)],
}

class StrobeController:
    def __init__(self):
        self.indices = {"kick": 0, "snare": 0, "hat": 0, "predicted": 0}
        self.current_color = (255, 0, 35)
        self.peak_scale = 1.0
        self.duration = 0.095
        self.flash_start = 0.0
        self.active = False

    def trigger(self, band: str, strength: float, now: float):
        key = band if band in BAND_PALETTES else "kick"
        if key == "predicted":
            palette_key = "kick"
        else:
            palette_key = key
        
        palette = BAND_PALETTES[palette_key]
        idx = self.indices[palette_key]
        self.current_color = palette[idx]
        self.indices[palette_key] = (idx + 1) % len(palette)

        s = max(0.0, min(1.0, float(strength)))
        self.peak_scale = 0.25 + 0.75 * s
        self.duration = 0.060 + 0.080 * s
        self.flash_start = now
        self.active = True

    def render(self, now: float, max_brightness: int, zero_fade: bool, dark_dim: int = 1) -> tuple[str, tuple[int, int, int] | None, int]:
        if not self.active:
            return ("blackout", None, 0)

        elapsed = now - self.flash_start
        if elapsed < 0.0:
            elapsed = 0.0

        if elapsed >= self.duration:
            self.active = False
            return ("blackout", None, 0)

        peak_dim = max(dark_dim, min(100, int(round(max_brightness * self.peak_scale))))

        if zero_fade:
            return ("rgb", self.current_color, peak_dim)
        else:
            frac = elapsed / self.duration
            if frac <= 0.40:
                return ("rgb", self.current_color, peak_dim)
            else:
                tail_frac = (frac - 0.40) / 0.60
                raw_dim = peak_dim * math.exp(-3.0 * tail_frac)
                stepped = int(round(raw_dim / 12.0) * 12)
                stepped = max(min(peak_dim, dark_dim + 4), min(peak_dim, stepped))
                return ("rgb", self.current_color, stepped)

    def reset(self):
        self.active = False


if __name__ == "__main__":
    # Self-tests
    ctrl = StrobeController()

    # (a) Check bands pick from respective palettes
    ctrl.trigger("kick", 0.5, 0.0)
    assert ctrl.current_color in BAND_PALETTES["kick"]
    ctrl.trigger("snare", 0.5, 1.0)
    assert ctrl.current_color in BAND_PALETTES["snare"]
    ctrl.trigger("hat", 0.5, 2.0)
    assert ctrl.current_color in BAND_PALETTES["hat"]

    # (b) Weak hit is dimmer and shorter than strong hit
    ctrl.trigger("kick", 0.2, 0.0)
    dur_weak = ctrl.duration
    _, _, dim_weak = ctrl.render(0.01, 100, True)

    ctrl.trigger("kick", 1.0, 0.0)
    dur_strong = ctrl.duration
    _, _, dim_strong = ctrl.render(0.01, 100, True)

    assert dur_weak < dur_strong
    assert dim_weak < dim_strong

    # (c) zero_fade=False steps down brightness after 40%
    ctrl.trigger("kick", 1.0, 0.0)
    dur = ctrl.duration
    # At t = 0.1 * dur (<= 0.40)
    mode1, col1, bright1 = ctrl.render(0.1 * dur, 100, False)
    assert mode1 == "rgb"
    # At t = 0.7 * dur (> 0.40)
    mode2, col2, bright2 = ctrl.render(0.7 * dur, 100, False)
    assert mode2 == "rgb"
    # At t >= dur -> blackout
    mode3, col3, bright3 = ctrl.render(dur, 100, False)
    assert mode3 == "blackout"

    # (d) zero_fade=True stays steady until >= duration
    ctrl.trigger("kick", 1.0, 0.0)
    dur = ctrl.duration
    _, _, b1 = ctrl.render(0.1 * dur, 100, True)
    _, _, b2 = ctrl.render(0.7 * dur, 100, True)
    assert b1 == b2
    m_end, _, _ = ctrl.render(dur, 100, True)
    assert m_end == "blackout"

    print("WIZ_STROBE_CTRL_OK")
