"""Local interference, as clocks, power supplies and switches make it."""

from __future__ import annotations

import numpy as np

from airsweeper.synth.base import IQ, Generator

RATE = 2_000_000


def _teeth(rng: np.random.Generator, count: int, spacing: float, half: int, wobble_hz: float) -> IQ:
    t = np.arange(count) / RATE
    # one clock drives every line, so they all drift together, in proportion to their number
    drift = wobble_hz * np.sin(2 * np.pi * (0.3 * t + rng.random())) / (2 * np.pi * 0.3)
    base = np.exp(2j * np.pi * (spacing * t + drift)).astype(np.complex64)
    out = np.zeros(count, np.complex64)
    turn = np.ones(count, np.complex64)
    for number in range(half + 1):
        level = 10 ** (-rng.uniform(0, 6) / 20)
        out += level * np.complex64(np.exp(2j * np.pi * rng.random())) * turn
        if number:
            out += level * np.complex64(np.exp(2j * np.pi * rng.random())) * np.conj(turn)
        turn = turn * base
    return out


def steady_comb(rng: np.random.Generator, seconds: float) -> IQ:
    count = round(seconds * RATE)
    spacing = rng.uniform(62_000, 86_000)
    out = _teeth(rng, count, spacing, int(840_000 / spacing), 3.0)
    return (out / np.sqrt(np.mean(np.abs(out) ** 2))).astype(np.complex64)


def pulsed_comb(rng: np.random.Generator, seconds: float) -> IQ:
    count = round(seconds * RATE)
    spacing = rng.uniform(90_000, 140_000)
    out = _teeth(rng, count, spacing, int(840_000 / spacing), 200.0)
    on = np.zeros(count, np.float32)
    at = rng.uniform(0, 0.1)
    while at < seconds:
        length = rng.uniform(0.03, 0.12)
        on[round(at * RATE) : round((at + length) * RATE)] = 1
        at += length + rng.uniform(0.08, 0.5)
    out *= on
    power = np.sum(np.abs(out) ** 2) / max(1.0, float(on.sum()))
    return (out / np.sqrt(power)).astype(np.complex64)


def pulses(rng: np.random.Generator, seconds: float) -> IQ:
    count = round(seconds * RATE)
    out = np.zeros(count, np.complex64)
    for at in np.arange(rng.uniform(0, 0.3), seconds, rng.uniform(0.15, 0.4)):
        length = round(rng.uniform(0.001, 0.003) * RATE)
        first = round(at * RATE)
        burst = rng.standard_normal((length, 2), np.float32).view(np.complex64)[:, 0]
        out[first : first + length] = burst[: max(0, count - first)] / np.sqrt(2)
    return out


def carrier(rng: np.random.Generator, seconds: float) -> IQ:
    t = np.arange(round(seconds * 48_000)) / 48_000
    phase = rng.random() + 0.5 * rng.uniform(-3, 3) * t * t / max(seconds, 1)
    return np.exp(2j * np.pi * phase).astype(np.complex64)


GENERATORS = (
    Generator("comb-steady", RATE, 21_000, (433_920_000, 433_920_000), steady_comb, 2.0),
    Generator("comb-pulsed", RATE, 21_000, (433_920_000, 433_920_000), pulsed_comb, 2.0),
    Generator("pulses", RATE, 1_900_000, (433_920_000, 433_920_000), pulses, 2.0),
    Generator("carrier", 48_000, 1000, (100_000_000, 900_000_000), carrier, 2.0),
)
