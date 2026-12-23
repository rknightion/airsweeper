"""Scenes: noise with several generated signals in it, written as a recording."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from scipy import fft, signal

from airsweeper.sigmf import Meta, write_iq
from airsweeper.synth.base import Generator

START = "2026-01-01T00:00:00Z"


@dataclass(frozen=True, slots=True)
class Placement:
    """One signal in a scene. snr_db is signal power over noise power in the signal's own width."""

    generator: Generator
    centre_hz: int
    snr_db: float
    start_s: float = 0.0
    seconds: float | None = None  # None: to the end
    drift_hz: float = 0.0


def resample(iq: NDArray[np.complex64], from_hz: float, to_hz: float) -> NDArray[np.complex64]:
    if from_hz == to_hz:
        return iq
    ratio = Fraction(to_hz / from_hz).limit_denominator(2000)
    return signal.resample_poly(iq, ratio.numerator, ratio.denominator).astype(np.complex64)


def _inside(
    iq: NDArray[np.complex64], from_hz: float, offset_hz: float, to_hz: float
) -> NDArray[np.complex64]:
    """Move a signal that is partly outside the recording. What is outside must not fold back in."""
    count = round(iq.size * to_hz / from_hz)
    step = from_hz / iq.size  # width of one line of the spectrum, the same before and after
    line = np.fft.fftfreq(iq.size, 1 / iq.size).astype(int) + round(offset_hz / step)
    keep = np.abs(line) < count // 2
    spectrum = np.zeros(count, np.complex128)
    spectrum[line[keep]] = np.fft.fft(iq)[keep]
    return (np.fft.ifft(spectrum) * (count / iq.size)).astype(np.complex64)


def mix(
    placements: Sequence[Placement],
    centre_hz: int,
    rate_hz: int,
    seconds: float,
    rng: np.random.Generator,
    noise_rms: float = 0.01,
    tilt_db: float = 1.0,
) -> NDArray[np.complex64]:
    """Noise plus the placed signals. noise_rms is the total over the whole rate, full scale 1.0."""
    count = round(rate_hz * seconds)
    out = rng.standard_normal((count, 2), np.float32).view(np.complex64)[:, 0]
    out *= noise_rms / np.sqrt(2)
    if tilt_db:  # a gentle slope, as a real front end has
        gain = 10 ** (tilt_db / 20) - 1
        out = (out + gain * 0.5 * np.concatenate([out[:1], out[:-1]])).astype(np.complex64)
    density = noise_rms**2 / rate_hz
    for item in placements:
        generator = item.generator
        length = item.seconds if item.seconds is not None else seconds - item.start_s
        length = max(min(length, seconds - item.start_s), 0.0)
        iq = generator.make(rng, length)
        offset = item.centre_hz - centre_hz
        if abs(offset) + generator.width_hz / 2 > rate_hz / 2:
            iq = _inside(iq, generator.rate_hz, offset, rate_hz)
            offset = 0
        else:
            iq = resample(iq, generator.rate_hz, rate_hz)
        first = round(item.start_s * rate_hz)
        iq = iq[: count - first]
        power = density * generator.width_hz * 10 ** (item.snr_db / 10)
        n = np.arange(iq.size, dtype=np.float64)
        phase = offset / rate_hz * n + 0.5 * item.drift_hz / rate_hz * n * n / max(1, iq.size)
        turn = np.exp(2j * np.pi * (phase % 1.0 + rng.random())).astype(np.complex64)
        out[first : first + iq.size] += np.float32(np.sqrt(power)) * iq * turn
    return out


def slope(iq: NDArray[np.complex64], slope_db: float) -> NDArray[np.complex64]:
    """Tilt a whole scene in a straight line by slope_db from its lowest to its highest frequency."""
    line = np.fft.fftfreq(iq.size).astype(np.float32)
    return fft.ifft(fft.fft(iq) * 10 ** (slope_db / 20 * line)).astype(np.complex64)


def drift(iq: NDArray[np.complex64], rate_hz: int, drift_db: float) -> NDArray[np.complex64]:
    """Let the gain of a whole scene wander up and down by drift_db, once in seven seconds."""
    turn = np.sin(2 * np.pi / 7 / rate_hz * np.arange(iq.size))
    return (iq * 10 ** (drift_db / 20 * turn)).astype(np.complex64)


def write_scene(
    folder: Path,
    name: str,
    iq: NDArray[np.complex64],
    centre_hz: int,
    rate_hz: int,
    usable_hz: int = 0,
    format_: str = "ci16_le",
    radio: str = "synthetic",
    start: str = START,
) -> Meta:
    meta = Meta(
        name=name,
        format=format_,
        rate_hz=rate_hz,
        centre_hz=centre_hz,
        samples=iq.size,
        start=start,
        file="",
        radio=radio,
        usable_hz=usable_hz or round(rate_hz * 0.83),
        dropped=0,
        synthetic=True,
    )
    return write_iq(folder, meta, iq)
