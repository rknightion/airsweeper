"""Shared by the tests: noise-only and one-signal recordings, made on the spot."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from airsweeper.sigmf import Meta, Reader
from airsweeper.synth.base import Generator
from airsweeper.synth.scene import Placement, mix, write_scene

CENTRE = 433_000_000
RATE = 2_400_000


def record(
    folder: Path,
    placements: list[Placement],
    seconds: float = 3.0,
    seed: int = 1,
    centre_hz: int = CENTRE,
    rate_hz: int = RATE,
    name: str = "scene",
    noise_rms: float = 0.01,
) -> tuple[Meta, Reader]:
    iq = mix(placements, centre_hz, rate_hz, seconds, np.random.default_rng(seed), noise_rms)
    meta = write_scene(folder, name, iq, centre_hz, rate_hz)
    return meta, Reader(folder, meta)


def tone(width_hz: float = 1000.0, burst_s: float | None = None) -> Generator:
    def make(rng: np.random.Generator, seconds: float) -> NDArray[np.complex64]:
        out = np.ones(round(seconds * 48_000), np.complex64)
        if burst_s:
            out[round(burst_s * 48_000) :] = 0
        return out

    return Generator("tone", 48_000, width_hz, (0, 0), make)
