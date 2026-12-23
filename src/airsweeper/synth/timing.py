"""Bursts whose timing says more than their waveform: a frequency hopper, and a device that repeats itself.

They follow no standard. The hopper visits channels on an even grid, each once in a cycle and always in the same order.
The repeating device sends one short burst at a fixed interval, with a small error of its clock.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

import numpy as np

from airsweeper.synth.base import IQ, Generator, gfsk, random_bits, unit

SPS = 5
BAUD = 19_200


def burst(rng: np.random.Generator, seconds: float) -> IQ:
    """Plain FSK data, 25 kHz wide."""
    bits = random_bits(rng, max(1, round(seconds * BAUD)))
    return gfsk(bits, SPS, SPS * BAUD, BAUD / 2, 0.5)


def hopper(
    rng: np.random.Generator,
    seconds: float,
    slots: int = 24,
    slot_s: float = 0.04,
    spacing_hz: float = 50_000.0,
    share: float = 0.85,
    levels_db: tuple[float, float] = (0.0, 0.0),
) -> IQ:
    """Every channel once in each cycle, always in the same order. levels_db is the range of the channels' strengths."""
    rate = 2_000_000
    out = np.zeros(round(seconds * rate), np.complex64)
    order = rng.permutation(slots)
    gain = 10 ** (rng.uniform(*levels_db, slots) / 20)
    begin = rng.uniform(0, slot_s)
    for n in range(int((seconds - begin) / slot_s)):
        channel = int(order[n % slots])
        iq = burst(rng, share * slot_s)
        first = round((begin + n * slot_s) * rate)
        count = min(round(iq.size * rate / (SPS * BAUD)), out.size - first)
        t = np.arange(count) / rate
        phase = np.interp(t * SPS * BAUD, np.arange(iq.size), np.unwrap(np.angle(iq)))
        phase += 2 * np.pi * (channel - (slots - 1) / 2) * spacing_hz * t
        out[first : first + count] = gain[channel] * np.exp(1j * phase)
    return out


def hiss(rng: np.random.Generator, seconds: float) -> IQ:
    """25 kHz of noise: a waveform that nothing can recognise, so that only its timing is left."""
    count = max(1, round(seconds * SPS * BAUD))
    lines = np.fft.fft(rng.standard_normal((count, 2)) @ np.array([1, 1j]))
    lines[np.abs(np.fft.fftfreq(count, 1 / (SPS * BAUD))) > 12_500] = 0
    return unit(np.fft.ifft(lines))


def repeater(
    rng: np.random.Generator,
    seconds: float,
    interval_s: float | None = None,
    burst_s: float = 0.03,
    jitter_s: float = 0.0005,
    waveform: Callable[[np.random.Generator, float], IQ] = burst,
) -> IQ:
    """The same device again and again."""
    interval = interval_s or rng.uniform(0.6, 1.2)
    rate = SPS * BAUD
    out = np.zeros(round(seconds * rate), np.complex64)
    for at in np.arange(rng.uniform(0, 0.5 * interval), seconds - burst_s, interval):
        first = round(max(0.0, at + rng.normal(0, jitter_s)) * rate)
        iq = waveform(rng, burst_s)[: out.size - first]
        out[first : first + iq.size] = iq
    return out


GENERATORS = (
    Generator("hopping", 2_000_000, 25_000, (866_500_000, 866_500_000), hopper, 8.0),
    Generator(
        "repeating",
        SPS * BAUD,
        25_000,
        (868_100_000, 869_400_000),
        partial(repeater, waveform=hiss),
        10.0,
    ),
)
