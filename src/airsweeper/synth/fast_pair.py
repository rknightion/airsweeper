"""Generated orthogonal binary FSK with a fresh random prefix in each scene."""

from __future__ import annotations

import numpy as np

from airsweeper.synth.base import IQ, Generator, fm, random_bits


def bursts(
    rng: np.random.Generator,
    seconds: float,
    *,
    uniform: bool = False,
    unique: bool = False,
    deviation: int = 38400,
) -> IQ:
    rate = 614400
    out = np.zeros(round(rate * seconds), np.complex64)
    header = random_bits(rng, 32)
    while np.count_nonzero(header[:16] != header[16:]) < 6 or not 9 <= header.sum() <= 23:
        header = random_bits(rng, 32)
    for at in range(rate // 20, out.size, rate // 7):
        if unique:
            header = random_bits(rng, 32)
        if uniform:
            header[16:] = header[:16]
        body = random_bits(rng, int(rng.choice([360, 600])))
        bits = np.r_[np.tile([0, 1], 12), header, body]
        wave = fm(np.repeat(np.where(bits, deviation, -deviation), 8), rate)
        out[at : at + wave.size] = wave[: out.size - at]
    return out


GENERATORS = (Generator("repeated-fsk-header", 614400, 155000, (863000000, 870000000), bursts),)
