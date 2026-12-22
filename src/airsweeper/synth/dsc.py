"""Generators for digital selective calling, the calling system of ships' radios (ITU-R M.493-16,
annex 1).

Stations are invented. No distress calls are made: the calls are routine calls, safety calls to all
ships, and tests.
"""

from __future__ import annotations

import numpy as np

from airsweeper.synth.base import IQ, Generator, fm, unit

VHF_RATE = 48_000
MF_RATE = 12_000
STATIONS = (999_000_001, 999_000_002, 999_000_003)
NOTHING = 126


def symbol(value: int) -> list[int]:
    """Ten bits: seven of data, least significant first, then the number of zeros among them."""
    data = [value >> place & 1 for place in range(7)]
    zeros = 7 - sum(data)
    return [*data, zeros >> 2 & 1, zeros >> 1 & 1, zeros & 1]


def identity(station: int) -> list[int]:
    """Nine digits and a zero, two digits in a symbol."""
    digits = f"{station:09d}0"
    return [int(digits[at : at + 2]) for at in range(0, 10, 2)]


def call(rng: np.random.Generator) -> list[int]:
    """Format specifier, address, category, sender, two telecommands, and channel or nothing."""
    to, sender = rng.choice(STATIONS, 2, replace=False)
    channel = [90, 0, int(rng.integers(6, 29)), NOTHING, NOTHING, NOTHING]
    kind = int(rng.integers(0, 3))
    if kind == 0:  # a routine call that asks for an answer
        return [120, *identity(to), 100, *identity(sender), 100, NOTHING, *channel, 117]
    if kind == 1:  # a safety call to all ships
        return [116, 108, *identity(sender), 100, NOTHING, *channel[:3], *[NOTHING] * 3, 127]
    return [120, *identity(to), 108, *identity(sender), 118, NOTHING, *[NOTHING] * 6, 117]


def sequence(rng: np.random.Generator, dots: int) -> list[int]:
    """Dots, phasing, and each symbol twice: again after four others have been sent."""
    message = call(rng)
    check = 0
    for value in message:
        check ^= value
    end = message[-1]
    first = [message[0], *message, check, end, end]
    second = [message[0], *message, check]
    sent = [125] * (12 + 2 * len(first))
    for place in range(8):
        sent[2 * place + 1] = 111 - place
    for place, value in enumerate(first):
        sent[12 + 2 * place] = value
    for place, value in enumerate(second):
        sent[17 + 2 * place] = value
    bits = [place % 2 for place in range(dots)]
    for value in sent:
        bits += symbol(value)
    return bits


def dsc_vhf(rng: np.random.Generator, seconds: float) -> IQ:
    """Phase modulation by a tone of 1300 Hz for a one and 2100 Hz for a zero, with index 2."""
    out = np.zeros(round(seconds * VHF_RATE), np.complex64)
    at = int(rng.uniform(0.02, 0.15) * VHF_RATE)
    while at < out.size:
        bits = np.array(sequence(rng, 20))
        tones = np.where(np.repeat(bits, VHF_RATE // 1200) > 0, 1300.0, 2100.0)
        angle = 2.0 * np.sin(2 * np.pi * np.cumsum(tones) / VHF_RATE)
        drift = 2 * np.pi * rng.uniform(-300, 300) / VHF_RATE * np.arange(angle.size)
        burst = np.exp(1j * (angle + drift)).astype(np.complex64)[: out.size - at]
        out[at : at + burst.size] = burst
        at += burst.size + int(rng.uniform(0.2, 0.6) * VHF_RATE)
    return unit(out)


def dsc_mf(rng: np.random.Generator, seconds: float) -> IQ:
    """Two frequencies 170 Hz apart, the higher one for a zero, at 100 baud."""
    out = np.zeros(round(seconds * MF_RATE), np.complex64)
    at = int(rng.uniform(0.1, 0.5) * MF_RATE)
    while at < out.size:
        bits = np.array(sequence(rng, 200))
        burst = fm(np.where(np.repeat(bits, MF_RATE // 100) > 0, -85.0, 85.0), MF_RATE)
        burst = burst[: out.size - at]
        out[at : at + burst.size] = burst
        at += burst.size + int(rng.uniform(0.5, 2.0) * MF_RATE)
    return unit(out)


GENERATORS = (
    Generator(
        type="dsc-vhf",
        rate_hz=VHF_RATE,
        width_hz=12_600,
        band_hz=(156_525_000, 156_525_000),
        make=dsc_vhf,
        min_seconds=1.5,
        markers=tuple(map(str, STATIONS)),
    ),
    Generator(
        type="dsc-mf",
        rate_hz=MF_RATE,
        width_hz=300,
        band_hz=(2_187_500, 2_187_500),
        make=dsc_mf,
        min_seconds=10.0,
        markers=tuple(map(str, STATIONS)),
    ),
)
