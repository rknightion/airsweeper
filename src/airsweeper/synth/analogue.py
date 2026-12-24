"""Analogue voice with invented speech-like audio."""

from __future__ import annotations

import numpy as np
from scipy import signal

from airsweeper.synth.base import IQ, Generator, fm, speech, unit

RATE = 48_000
TONES = (67.0, 88.5, 103.5, 118.8, 141.3, 192.8, 250.3)


def _golay(data: int) -> int:
    """The 11 check bits of the (23,12) Golay code used by digital squelch."""
    value = data << 11
    for shift in range(11, -1, -1):
        if value & (1 << (shift + 11)):
            value ^= 0b110001110101 << shift
    return value


def dcs_bits(code: str) -> list[int]:
    """The 23 bits of a digital squelch code, in the order they are sent: data then checks, low bits first."""
    data = 0b100 << 9 | int(code, 8)
    word = _golay(data) << 12 | data
    return [(word >> i) & 1 for i in range(23)]


def access_tone(rng: np.random.Generator, count: int, kind: str) -> np.ndarray:
    t = np.arange(count) / RATE
    if kind == "ctcss":
        return np.sin(2 * np.pi * rng.choice(TONES) * t)
    if kind == "dcs":
        bits = np.array(dcs_bits(str(rng.choice(["023", "114", "251", "546", "732"]))))
        levels = bits[(t * 134.4).astype(int) % 23] * 2.0 - 1
        sos = signal.butter(2, 250, fs=RATE, output="sos")
        return signal.sosfilt(sos, levels)
    return np.zeros(count)


def nfm(rng: np.random.Generator, seconds: float, access: str | None = None) -> IQ:
    count = round(seconds * RATE)
    kind = access if access is not None else str(rng.choice(["ctcss", "dcs", "none"]))
    voice = speech(rng, count, RATE)
    return fm(2200 * voice + 350 * access_tone(rng, count, kind), RATE)


def am(rng: np.random.Generator, seconds: float) -> IQ:
    count = round(seconds * RATE)
    return unit((1 + 0.8 * speech(rng, count, RATE)).astype(np.complex64))


def ssb(rng: np.random.Generator, seconds: float) -> IQ:
    voice = speech(rng, round(seconds * RATE), RATE)
    sos = signal.cheby2(10, 60, [280, 2800], "bandpass", fs=RATE, output="sos")
    upper = signal.hilbert(signal.sosfilt(sos, voice))
    if rng.random() < 0.5:
        upper = np.conj(upper)
    return unit(upper)


GENERATORS = (
    Generator("nfm-voice", RATE, 9000, (446_006_250, 446_193_750), nfm, 2.0),
    Generator("am-voice", RATE, 6000, (118_000_000, 136_900_000), am, 2.0),
    Generator("ssb-voice", RATE, 2700, (144_200_000, 144_390_000), ssb, 3.0),
)


def squelch(seconds: float, clock: float = 1.0, *, broken: bool = False) -> IQ:
    """A repeated digital access code with no voice and a small tuning offset."""
    bits = np.array(dcs_bits("023"))
    if broken:
        bits[3] ^= 1
    t = np.arange(round(seconds * RATE)) / RATE
    base = bits[(134.4 * clock * t).astype(int) % 23] * 2.0 - 1
    low = signal.sosfilt(signal.butter(2, 250, fs=RATE, output="sos"), base)
    return fm(180 + 420 * low, RATE)
