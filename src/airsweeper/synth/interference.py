"""Local interference, as clocks, power supplies and switches make it. Idle 100BASE-TX follows ANSI X3.263."""

from __future__ import annotations

import numpy as np
from scipy import fft

from airsweeper.synth.base import IQ, Generator, unit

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


ETHERNET_RATE = 4_800_000


def ethernet(
    rng: np.random.Generator,
    seconds: float,
    *,
    shuffled: bool = False,
    centre_line: int | None = None,
) -> IQ:
    """A slice of the idle MLT-3 spectrum, with optional wrong line strengths."""
    stream = [1] * 11
    for _ in range(2047):
        stream.append(stream[-11] ^ stream[-9])
    stage = 0
    wave = []
    for bit in stream[11:] * 4:
        if not bit:
            stage = (stage + 1) % 4
        wave.append((0, 1, 0, -1)[stage])
    spacing = 125e6 / len(wave)
    centre = rng.uniform(140e6, 170e6) if centre_line is None else centre_line * spacing
    lines = np.arange(round((centre - 2.25e6) / spacing), round((centre + 2.25e6) / spacing))
    coefficients = np.fft.fft(wave)[lines % len(wave)] * np.sinc(lines / len(wave))
    if shuffled:
        # Keep exactly the same teeth and power distribution.
        for parity in (0, 1):
            rng.shuffle(coefficients[parity::2])
    spectrum = np.zeros(round(seconds * ETHERNET_RATE), np.complex64)
    if not spectrum.size:
        return spectrum
    indices = np.rint((lines * spacing - centre) * seconds).astype(int)
    np.add.at(spectrum, indices, coefficients)
    return unit(fft.ifft(spectrum))


def display(
    rng: np.random.Generator, seconds: float, *, frame_hz: float = 60, line_hz: float = 67_500
) -> IQ:
    """Video timing in the envelope, with independent frame and line phase."""
    t = np.arange(round(seconds * 400_000)) / 400_000
    frames = 1 + 0.55 * np.cos(2 * np.pi * (frame_hz * t + rng.random()))
    lines = 1 + 0.85 * np.cos(2 * np.pi * (line_hz * t + rng.random()))
    return (frames * lines / np.sqrt((1 + 0.55**2 / 2) * (1 + 0.85**2 / 2))).astype(np.complex64)


def mains(
    rng: np.random.Generator, seconds: float, *, rate: float = 50, smooth: bool = False
) -> IQ:
    """Short pulses from a switch, or a smooth hum for the negative control."""
    t = np.arange(round(seconds * 48_000)) / 48_000
    phase = (rate * t + rng.random()) % 1
    if smooth:
        return (1 + 0.6 * np.cos(2 * np.pi * phase)).astype(np.complex64)
    on = phase < 0.09
    wave = np.zeros(t.size, np.complex64)
    wave[on] = np.sqrt(2) * np.sin(np.pi * phase[on] / 0.09)
    return wave


def harmonics(rng: np.random.Generator, seconds: float, *, fault: str = "", count: int = 2) -> IQ:
    """Multiples of one sweeping oscillator. The first is 40 MHz at mid-sweep."""
    rate = 1_200_000
    out = np.zeros(round(seconds * rate), np.complex64)
    t = np.arange(round(0.0045 * rate)) / rate - 0.00225
    for start in (0.09, 0.36, 0.79):
        slope = rng.uniform(2.5e6, 3.5e6)
        for number in range(100, 100 + count):
            if number == 101 and fault == "single":
                continue
            at = round((start + (0.015 if number == 101 and fault == "late" else 0)) * rate)
            if at >= out.size:
                continue
            drift = -slope * number / 100
            hz = (number - 100 - (count - 1) / 2) * 400_000
            if number == 101:
                if fault == "opposite":
                    drift *= -1
                if fault == "slower":
                    drift *= 0.55
                if fault == "unrelated":
                    hz += 1800
            if fault == "flat":
                drift = 0
            sweep = np.exp(2j * np.pi * (hz * t + 0.5 * drift * t**2 + rng.random()))
            out[at : at + t.size] += sweep[: out.size - at].astype(np.complex64) / np.sqrt(count)
    return out


GENERATORS = (
    Generator("display-timing", 400_000, 150_000, (100_000_000, 600_000_000), display),
    Generator("mains-pulses", 48_000, 5000, (100_000_000, 600_000_000), mains),
    Generator(
        "drifting-harmonics",
        1_200_000,
        36_000,
        (40_200_000, 40_200_000),
        harmonics,
        min_rate_hz=1_200_000,
    ),
    Generator(
        "ethernet-100tx",
        ETHERNET_RATE,
        4_500_000,
        (140_000_000, 170_000_000),
        ethernet,
        min_rate_hz=ETHERNET_RATE,
    ),
    Generator("comb-steady", RATE, 21_000, (433_920_000, 433_920_000), steady_comb, 2.0),
    Generator("comb-pulsed", RATE, 21_000, (433_920_000, 433_920_000), pulsed_comb, 2.0),
    Generator("pulses", RATE, 1_900_000, (433_920_000, 433_920_000), pulses, 2.0),
    Generator("carrier", 48_000, 1000, (100_000_000, 900_000_000), carrier, 2.0),
)
