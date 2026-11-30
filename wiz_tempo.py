#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""
Beat-Grid Tempo Tracker with 40ms predictive lead using Python stdlib only.
"""

from collections import deque
import math


class TempoTracker:
    """Tracks kick timestamps & inter-kick intervals in 0.343s..0.800s (~75–175 BPM)."""

    def __init__(self):
        self.intervals = deque(maxlen=16)
        self.last_kick_time = 0.0
        self.period = 0.0
        self.confidence = 0.0
        self.next_beat_time = 0.0

    def reset(self):
        """Resets all state cleanly."""
        self.intervals.clear()
        self.last_kick_time = 0.0
        self.period = 0.0
        self.confidence = 0.0
        self.next_beat_time = 0.0

    def on_kick(self, now: float, strength: float = 1.0):
        """Process a kick event."""
        if self.last_kick_time > 0 and (now - self.last_kick_time) < 0.20:
            return

        if self.last_kick_time > 0:
            dt = now - self.last_kick_time
            # Fold dt into [0.343, 0.800] by halving or doubling at most 2 times
            for _ in range(2):
                if dt < 0.343:
                    dt *= 2.0
                elif dt > 0.800:
                    dt *= 0.5
                else:
                    break
            if 0.343 <= dt <= 0.800:
                self.intervals.append(dt)

        self.last_kick_time = now

        # Recompute period (median of self.intervals)
        if self.intervals:
            sorted_intervals = sorted(self.intervals)
            n = len(sorted_intervals)
            if n % 2 == 1:
                self.period = sorted_intervals[n // 2]
            else:
                self.period = (
                    sorted_intervals[n // 2 - 1] + sorted_intervals[n // 2]
                ) / 2.0

        # Recompute confidence
        if len(self.intervals) >= 4 and self.period > 0:
            matches = sum(
                1
                for x in self.intervals
                if abs(x - self.period) <= 0.12 * self.period
            )
            self.confidence = matches / len(self.intervals)
        else:
            self.confidence = 0.0

        # Phase-lock self.next_beat_time
        if self.confidence >= 0.55 and self.period > 0:
            if self.next_beat_time <= 0.0:
                self.next_beat_time = now + self.period
            else:
                # Align next_beat_time toward now + period with gentle blending
                # Find expected grid relative to now
                # We want next_beat_time to be approximately now + period, aligned with existing grid
                diff = self.next_beat_time - now
                # shift by integer multiples of period so diff is close to period
                if self.period > 0:
                    k = round((self.period - diff) / self.period)
                    target_grid = self.next_beat_time + k * self.period
                    # Blend target_grid 25% toward now + period / gentle lock
                    ideal = now + self.period
                    self.next_beat_time = (
                        target_grid * 0.75 + ideal * 0.25
                    )
            # Ensure next_beat_time > now + 0.15 * period
            while self.next_beat_time <= now + 0.15 * self.period:
                self.next_beat_time += self.period

    def check_predicted_beat(
        self, now: float, lead_sec: float = 0.040
    ) -> float | None:
        """Check if a predicted beat is approaching within lead_sec."""
        if (
            self.last_kick_time > 0
            and (now - self.last_kick_time) > 2.5
        ):
            self.confidence = 0.0
            self.next_beat_time = 0.0
            return None

        if (
            self.confidence >= 0.55
            and self.period > 0
            and self.next_beat_time > 0
        ):
            # Advance next_beat_time if it's behind now - lead_sec
            while self.next_beat_time <= now - lead_sec:
                self.next_beat_time += self.period

            if now >= (self.next_beat_time - lead_sec):
                too_close = (now - self.last_kick_time) < (
                    self.period * 0.55
                )
                self.next_beat_time += self.period
                if not too_close:
                    return 0.55

        return None


if __name__ == "__main__":
    # Self-tests
    tracker = TempoTracker()

    # (a) 120 BPM kicks (0.500s interval starting at t = 1.0, for 6 kicks: 1.0, 1.5, 2.0, 2.5, 3.0, 3.5)
    kicks = [1.0, 1.5, 2.0, 2.5, 3.0, 3.5]
    for k in kicks:
        tracker.on_kick(k)

    assert (
        abs(tracker.period - 0.500) < 0.01
    ), f"Period mismatch: {tracker.period}"
    assert (
        tracker.confidence >= 0.7
    ), f"Confidence too low: {tracker.confidence}"

    # (b) Skip kick #7 (no kick at 4.0): check timestamps stepping 10ms around 3.96s
    # At t=3.5, next beat should be around 4.0. With lead=0.040, check_predicted_beat should trigger around 3.96s.
    triggered = False
    t = 3.80
    while t <= 4.10:
        res = tracker.check_predicted_beat(t, lead_sec=0.040)
        if res is not None:
            if abs(t - 3.96) < 0.03:
                triggered = True
                break
        t += 0.01

    assert triggered, f"Predictive lead did not trigger around 3.96s (t={t})"

    # (c) Irregular intervals (non-harmonic: [0.37, 0.53, 0.41, 0.69, 0.44, 0.79])
    tracker.reset()
    irr_kicks = [1.0]
    intervals = [0.37, 0.53, 0.41, 0.69, 0.44, 0.79]
    curr = 1.0
    for iv in intervals:
        curr += iv
        irr_kicks.append(curr)

    for k in irr_kicks:
        tracker.on_kick(k)

    assert (
        tracker.confidence < 0.55
    ), f"Confidence too high for irregular intervals: {tracker.confidence}"

    # (d) Decay after > 2.5s without kicks sets confidence == 0.0
    # Last kick was at irr_kicks[-1]. Advance now by 2.6s.
    res = tracker.check_predicted_beat(irr_kicks[-1] + 2.6, lead_sec=0.040)
    assert (
        tracker.confidence == 0.0
    ), f"Confidence did not decay: {tracker.confidence}"
    assert tracker.next_beat_time == 0.0

    print("WIZ_TEMPO_OK")
