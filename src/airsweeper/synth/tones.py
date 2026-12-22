"""Signalling tones on an FM voice channel: DTMF, and the five-tone systems ZVEI, CCIR and EEA.

DTMF is ITU-T Q.23, with times from Q.24. The tone tables of the five-tone systems are the ones that the open source
decoder multimon-ng and the Wikipedia article "Selcall" agree on. Tones last 70 ms in ZVEI, 100 ms in CCIR and 40 ms in
EEA. A digit that repeats is sent as the repeat tone, E.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np
from numpy.typing import NDArray

from airsweeper.synth.base import IQ, Generator, fm, speech

RATE = 48_000
DEVIATION_HZ = 2500.0
CALLED = "73519"
DIALLED = "7351940"

ZVEI = (2400, 1060, 1160, 1270, 1400, 1530, 1670, 1830, 2000, 2200, 2800, 810, 970, 885, 2600, 680)
CCIR = (
    1981,
    1124,
    1197,
    1275,
    1358,
    1446,
    1540,
    1640,
    1747,
    1860,
    2400,
    930,
    2247,
    991,
    2110,
    1055,
)
EEA = (1981, 1124, 1197, 1275, 1358, 1446, 1540, 1640, 1747, 1860, 1055, 930, 2400, 991, 2110, 2247)
REPEAT = 14

LOW = (697, 770, 852, 941)
HIGH = (1209, 1336, 1477, 1633)
KEYS = "123A456B789C*0#D"

type Audio = NDArray[np.float64]


def _five_tone(digits: str, table: Sequence[int], tone_s: float) -> Audio:
    """Tones follow each other with no gap and no jump in phase."""
    codes: list[int] = []
    for digit in digits:
        code = int(digit)
        codes.append(REPEAT if codes and codes[-1] == code else code)
    hz = np.repeat([float(table[code]) for code in codes], round(tone_s * RATE))
    return np.sin(2 * np.pi * np.cumsum(hz) / RATE)


def _dial(rng: np.random.Generator, digits: str) -> Audio:
    on, off = rng.uniform(0.06, 0.12), rng.uniform(0.05, 0.12)
    t = np.arange(round(on * RATE)) / RATE
    parts = []
    for digit in digits:
        row, column = divmod(KEYS.index(digit), 4)
        low, high = np.sin(2 * np.pi * LOW[row] * t), np.sin(2 * np.pi * HIGH[column] * t)
        parts += [0.44 * low + 0.56 * high, np.zeros(round(off * RATE))]
    return np.concatenate(parts)


def _channel(call: Callable[[np.random.Generator, bool], Audio]) -> Callable[..., IQ]:
    """An open microphone, the call, some speech, and round again. The first call has the marker."""

    def make(rng: np.random.Generator, seconds: float) -> IQ:
        count = round(seconds * RATE)
        parts = [np.zeros(round(rng.uniform(0.05, 0.2) * RATE))]
        while sum(part.size for part in parts) < count:
            parts.append(0.8 * call(rng, len(parts) == 1))
            parts.append(np.zeros(round(0.15 * RATE)))
            parts.append(speech(rng, round(rng.uniform(0.6, 1.2) * RATE), RATE))
        hiss = 0.01 * rng.standard_normal(count)
        return fm((np.concatenate(parts)[:count] + hiss) * DEVIATION_HZ, RATE)

    return make


def _digits(rng: np.random.Generator, marker: str, first: bool) -> str:
    if first:
        return marker
    return "".join(str(d) for d in rng.integers(0, 10, len(marker)))


def _generator(type_id: str, marker: str, make: Callable[..., IQ]) -> Generator:
    band = (433_000_000, 434_000_000) if type_id == "dtmf" else (165_050_000, 168_250_000)
    return Generator(type_id, RATE, 5_500, band, make, min_seconds=1.5, markers=(marker,))


GENERATORS = (
    _generator(
        "dtmf", DIALLED, _channel(lambda rng, first: _dial(rng, _digits(rng, DIALLED, first)))
    ),
    _generator(
        "zvei",
        CALLED,
        _channel(lambda rng, first: _five_tone(_digits(rng, CALLED, first), ZVEI, 0.07)),
    ),
    _generator(
        "ccir",
        CALLED,
        _channel(lambda rng, first: _five_tone(_digits(rng, CALLED, first), CCIR, 0.1)),
    ),
    _generator(
        "eea",
        CALLED,
        _channel(lambda rng, first: _five_tone(_digits(rng, CALLED, first), EEA, 0.04)),
    ),
)
