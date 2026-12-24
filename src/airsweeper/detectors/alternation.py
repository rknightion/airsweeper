"""Measure brief FM pulses with a 32 kHz alternating lead.

The timing windows are empirical. No standard, sync word or payload check is known.
A 32 kHz line fits alternating symbols at 64 kbaud but does not prove that rate.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Literal

import numpy as np
from scipy.ndimage import uniform_filter1d

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact


class Alternation:
    name = "alternation"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("alternating-pulse",)
    needs = ()
    facts: Mapping[str, Fact] = {
        "duration": Fact("s", 0.00045, 0.00118),
        "alternation": Fact("Hz", 32000, 32000),
        "line": Fact("Hz", 10000, 30000),
    }

    def wants(self, candidate: Candidate) -> bool:
        return 45000 <= candidate.width_hz <= 200000

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        rate = subject.rate_hz
        if rate < 200000:
            return
        # Exclude the ramp and the end of the shorter pulse. Both forms
        # have at least twelve complete cycles in this interval.
        n = round(rate * 0.000375)
        reference = np.exp(-2j * np.pi * 32000 * np.arange(n) / rate)
        for piece in subject.pieces:
            x = subject.iq[piece]
            if x.size < rate * 0.00045:
                continue
            power = uniform_filter1d(abs(x) ** 2, round(rate * 0.000024))
            on = power > 3 * np.median(power)
            edges = np.flatnonzero(np.diff(np.r_[False, on, False])).reshape(-1, 2)
            for start, end in edges:
                duration = float(end - start) / rate
                if start == 0 or end == x.size:
                    continue
                if not (0.00045 <= duration <= 0.00059 or 0.00099 <= duration <= 0.00118):
                    continue
                at = start + round(rate * 0.00006)
                y = x[at : at + n + 1]
                hz = np.angle(y[1:] * y[:-1].conj()) * (rate / (2 * np.pi))
                line = float(abs(hz @ reference) / n)
                if abs(hz.mean()) > 10000 or not 10000 <= line <= 30000:
                    continue
                if line < 0.4 * hz.std():
                    continue
                yield Evidence(
                    "alternating-pulse",
                    Certainty.MEASURED,
                    0.8,
                    {"duration": duration, "alternation": 32000, "line": round(line)},
                )
                return


DETECTORS = (Alternation(),)
