"""Mode S replies and ADS-B squitters on 1090 MHz, built from ICAO Annex 10 volume IV, 3.1.2.

A frame is four preamble pulses and 56 or 112 bits, one a microsecond, each a half-microsecond pulse
in the first or the second half of its place. The last 24 bits are a CRC, plain in squitters and
combined with the address in other replies.
"""

from __future__ import annotations

import numpy as np

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, random_bits, unit

RATE = 8_000_000
CHIP = RATE // 2_000_000
CRC24 = 0xFFF409
PREAMBLE = (0, 2, 7, 9)  # half microseconds
AIRCRAFT = tuple(0xF00001 + i for i in range(6))  # a block that no state gives to aircraft
CALL_SIGN = "TEST1"


def _frame(head: Bits, overlay: int) -> Bits:
    return np.concatenate([head, bits_of(crc(head, CRC24, 24) ^ overlay, 24)])


def _acquisition(address: int) -> Bits:
    """Downlink format 11 as an unasked squitter: the interrogator code is zero."""
    return _frame(np.concatenate([bits_of(11, 5), bits_of(5, 3), bits_of(address, 24)]), 0)


def _name() -> Bits:
    letters = [ord(c) & 0x3F for c in CALL_SIGN.ljust(8)]
    return np.concatenate([bits_of(4, 5), bits_of(0, 3), *(bits_of(c, 6) for c in letters)])


def _squitter(rng: np.random.Generator, address: int) -> Bits:
    message = _name() if rng.random() < 0.2 else random_bits(rng, 56)
    return _frame(np.concatenate([bits_of(17, 5), bits_of(5, 3), bits_of(address, 24), message]), 0)


def _reply(rng: np.random.Generator, address: int) -> Bits:
    """An answer to an interrogation, whose check bits carry the address."""
    kind = int(rng.choice([0, 4, 5, 20, 21]))
    return _frame(
        np.concatenate([bits_of(kind, 5), random_bits(rng, 83 if kind > 15 else 27)]), address
    )


def _pulses(bits: Bits) -> np.ndarray:
    chips = np.zeros(16 + 2 * bits.size, np.float32)
    chips[list(PREAMBLE)] = 1
    chips[16 + 2 * np.arange(bits.size) + (1 - bits.astype(int))] = 1
    return np.repeat(chips, CHIP)


def _traffic(rng: np.random.Generator, seconds: float, squitters: bool) -> IQ:
    count = round(seconds * RATE)
    out = np.zeros(count, np.complex64)
    levels = 10 ** (rng.uniform(-3, 0, len(AIRCRAFT)) / 20)
    for start in np.sort(rng.integers(0, max(1, count - 130 * 2 * CHIP), round(60 * seconds) + 10)):
        which = int(rng.integers(len(AIRCRAFT)))
        draw = rng.random()
        if draw < 0.45:
            bits = _squitter(rng, AIRCRAFT[which]) if squitters else _acquisition(AIRCRAFT[which])
        elif draw < 0.6:
            bits = _acquisition(AIRCRAFT[which])
        else:
            bits = _reply(rng, AIRCRAFT[which])
        pulses = _pulses(bits)
        if out[start : start + pulses.size].any():
            continue
        # a transponder may be up to 1 MHz off, and its phase has nothing to do with the last frame
        turns = rng.uniform(-3e5, 3e5) / RATE * np.arange(pulses.size) + rng.random()
        out[start : start + pulses.size] = levels[which] * pulses * np.exp(2j * np.pi * turns)
    return unit(out)


def ads_b(rng: np.random.Generator, seconds: float) -> IQ:
    return _traffic(rng, seconds, squitters=True)


def mode_s(rng: np.random.Generator, seconds: float) -> IQ:
    return _traffic(rng, seconds, squitters=False)


MARKERS = (CALL_SIGN, *(f"{a:06X}" for a in AIRCRAFT), *(str(a) for a in AIRCRAFT))

GENERATORS = (
    Generator("ads-b", RATE, 2_600_000, (1_090_000_000, 1_090_000_000), ads_b, 1.0, MARKERS),
    Generator("mode-s", RATE, 2_600_000, (1_090_000_000, 1_090_000_000), mode_s, 1.0, MARKERS),
)
