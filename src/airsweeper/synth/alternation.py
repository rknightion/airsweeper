"""Invented FM pulses with alternating tones and an optional random tail."""

from __future__ import annotations

import numpy as np

from airsweeper.synth.base import IQ, Generator, fm


def pulses(rng: np.random.Generator, seconds: float) -> IQ:
    out = np.zeros(round(512000 * seconds), np.complex64)
    for at in range(8000, len(out) - 600, 6000):
        levels = np.tile([-1, 1], 16)
        if rng.integers(2):
            levels = np.r_[levels, rng.choice([-1, 1], 36)]
        hz = np.repeat(levels, 8) * 26000 + rng.uniform(-4000, 4000)
        out[at : at + len(hz)] = fm(hz, 512000)
    return out


GENERATORS = (Generator("alternating-pulse", 512000, 120000, (863000000, 870000000), pulses),)
