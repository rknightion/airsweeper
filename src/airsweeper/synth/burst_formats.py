"""Synthetic pulse trains and two-level bursts for formats without published checks."""

from __future__ import annotations

from functools import partial

import numpy as np

from airsweeper.synth.base import IQ, Generator, bits_of, fm, random_bits


def ppm(
    rng: np.random.Generator, seconds: float, *, size: int, copies: int = 4, shuffle: bool = False
) -> IQ:
    pulse, short, long, reset = (240, 280, 640, 1820) if size == 24 else (490, 980, 1950, 3900)
    gaps = rng.choice([short, long], size)
    out = np.zeros(round(100000 * seconds), np.complex64)
    pos = 4000
    for _ in range(copies):
        if shuffle:
            rng.shuffle(gaps)
        for gap in [*gaps, reset]:
            high = round(pulse * rng.uniform(0.96, 1.04) / 10)
            out[pos : pos + high] = 1
            pos += high + round(gap * rng.uniform(0.96, 1.04) / 10)
    return out


def pairs(rng: np.random.Generator, seconds: float, *, delay: float = 0.039) -> IQ:
    rate = 25000
    out = np.zeros(round(rate * seconds), np.complex64)
    deviation = rng.uniform(2100, 2500)
    for t in np.arange(0.06, seconds - 0.06, rng.uniform(0.498, 0.502)):
        for offset, size in (
            (0, int(rng.integers(151, 166))),
            (delay + rng.uniform(-0.001, 0.001), int(rng.integers(63, 75))),
        ):
            at = round((t + offset) * rate)
            bits = random_bits(rng, size)
            wave = fm(np.repeat(np.where(bits, deviation, -deviation), 5), rate)
            out[at : at + wave.size] = wave[: max(0, out.size - at)]
    return out


def framed(rng: np.random.Generator, seconds: float, *, sync: int = 0x2DD4, extra: int = 0) -> IQ:
    rate = 240000
    out = np.zeros(round(rate * seconds), np.complex64)
    for at in range(rate // 20, out.size, rate // 5):
        size = int(rng.choice([25, 28]))
        bits = np.concatenate(
            [
                np.tile(bits_of(1, 2), int(rng.integers(31, 35))),
                bits_of(sync, 16),
                bits_of(size, 8),
                random_bits(rng, 8 * (size + extra)),
            ]
        )
        deviation = rng.uniform(17000, 21000)
        carrier = rng.uniform(-1500, 1500)
        wave = fm(np.repeat(carrier + np.where(bits, deviation, -deviation), 8), rate)
        out[at : at + wave.size] = wave[: out.size - at]
    return out


BAND = (433050000, 434790000)
GENERATORS = (
    Generator("ppm-24", 100000, 10000, BAND, partial(ppm, size=24)),
    Generator("ppm-36", 100000, 8000, BAND, partial(ppm, size=36)),
    Generator("fsk-pairs", 25000, 11000, BAND, pairs, min_seconds=1.5),
    Generator("fsk-length-30k", 240000, 75000, BAND, framed),
)
