"""TI CC1101 variable-length framing with a generated sync and payload."""

from __future__ import annotations

import numpy as np

from airsweeper.synth.base import IQ, Generator, fm
from airsweeper.synth.srd import _cc_body


def make(
    rng: np.random.Generator,
    seconds: float,
    *,
    bad: bool = False,
    repeat: bool = True,
    extra: bool = False,
) -> IQ:
    fs = 400000
    out = np.zeros(round(fs * seconds), np.complex64)
    for start in range(fs // 20, len(out), fs // 5):
        sync = list(rng.bytes(2))
        bits = np.unpackbits(
            np.array(
                [0xAA] * 4
                + sync
                + [sync[0] ^ int(not repeat), sync[1]]
                + _cc_body(rng, bad, int(rng.integers(16, 65)))
                + ([0xAA] * 4 if extra else []),
                dtype="u1",
            )
        )
        wave = fm(np.repeat(np.where(bits, 25000.0, -25000.0), 8), fs)
        out[start : start + len(wave)] = wave[: len(out) - start]
    return out


GENERATORS = (Generator("cc-50000", 400000, 105000, (863000000, 870000000), make),)
