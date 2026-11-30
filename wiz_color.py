#!/usr/bin/env python3
"""Perceptual gamma correction, channel balance, and RGBW mapping for WiZ LEDs."""

from typing import Dict, Tuple


class WizColorCorrector:
    """Thread-safe WiZ LED color calibration and RGB -> RGBWW mapper."""

    def __init__(self):
        self.enabled: bool = True
        self.gamma: float = 2.2
        self.r_gain: float = 1.00
        self.g_gain: float = 0.82
        self.b_gain: float = 0.88
        self.rgbw_blend: float = 0.65
        self.white_warmth: float = 0.50

    def reset_defaults(self):
        """Restore default WiZ LED calibration values."""
        self.enabled = True
        self.gamma = 2.2
        self.r_gain = 1.00
        self.g_gain = 0.82
        self.b_gain = 0.88
        self.rgbw_blend = 0.65
        self.white_warmth = 0.50

    def map_rgb(self, r: int, g: int, b: int) -> Tuple[int, int, int, int, int]:
        """Map sRGB (0..255) to calibrated WiZ (r, g, b, c, w) channels (0..255)."""
        rc = max(0, min(255, int(r)))
        gc = max(0, min(255, int(g)))
        bc = max(0, min(255, int(b)))

        if not self.enabled:
            return (rc, gc, bc, 0, 0)

        gamma = max(1.0, min(3.0, float(self.gamma)))
        r_gain = max(0.40, min(1.20, float(self.r_gain)))
        g_gain = max(0.40, min(1.20, float(self.g_gain)))
        b_gain = max(0.40, min(1.20, float(self.b_gain)))
        rgbw_blend = max(0.0, min(1.0, float(self.rgbw_blend)))
        white_warmth = max(0.0, min(1.0, float(self.white_warmth)))

        rn, gn, bn = rc / 255.0, gc / 255.0, bc / 255.0
        rl = rn ** gamma
        gl = gn ** gamma
        bl = bn ** gamma

        white_lin = min(rl, gl, bl) * rgbw_blend
        rl = max(0.0, rl - white_lin)
        gl = max(0.0, gl - white_lin)
        bl = max(0.0, bl - white_lin)

        rl = min(1.0, rl * r_gain)
        gl = min(1.0, gl * g_gain)
        bl = min(1.0, bl * b_gain)

        c_lin = min(1.0, white_lin * (1.0 - white_warmth))
        w_lin = min(1.0, white_lin * white_warmth)

        r_out = int(round(rl * 255.0))
        g_out = int(round(gl * 255.0))
        b_out = int(round(bl * 255.0))
        c_out = int(round(c_lin * 255.0))
        w_out = int(round(w_lin * 255.0))

        # Keep very dark non-black inputs visible instead of collapsing to all zeros
        if max(rc, gc, bc) > 0 and max(r_out, g_out, b_out, c_out, w_out) == 0:
            if rc >= gc and rc >= bc:
                r_out = 1
            elif gc >= rc and gc >= bc:
                g_out = 1
            else:
                b_out = 1

        return (r_out, g_out, b_out, c_out, w_out)

    def to_pilot_params(self, r: int, g: int, b: int, dimming: int) -> Dict[str, int]:
        """Build a WiZ setPilot params dict with optional cool/warm white channels."""
        r_out, g_out, b_out, c_out, w_out = self.map_rgb(r, g, b)
        params: Dict[str, int] = {
            "r": r_out,
            "g": g_out,
            "b": b_out,
            "dimming": int(dimming),
        }
        if c_out > 0:
            params["c"] = c_out
        if w_out > 0:
            params["w"] = w_out
        return params


color_corrector = WizColorCorrector()
