"""One trial: generated signals in noise, through the whole analysis. Shared by the benchmark and the tests."""

from __future__ import annotations

import tempfile
from collections.abc import Iterable
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from airsweeper.candidates import find
from airsweeper.catalogue import Observed
from airsweeper.examine import Examiner
from airsweeper.model import Candidate
from airsweeper.sigmf import Reader
from airsweeper.survey import make_survey
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement, mix, write_scene
from airsweeper.taxonomy import load


def analyse(
    placements: list[Placement],
    centre_hz: int,
    seconds: float,
    seed: int = 1,
    rate_hz: int = 2_400_000,
    detectors: Iterable[str] | None = None,
    store_content_for: tuple[str, ...] = (),
) -> tuple[Observed, ...]:
    """Every observation of a scene. detectors limits which detectors run; None runs them all."""
    iq = mix(placements, centre_hz, rate_hz, seconds, np.random.default_rng(seed))
    return examine_iq(iq, centre_hz, rate_hz, detectors, store_content_for)


def examine_iq(
    iq: NDArray[np.complex64],
    centre_hz: int,
    rate_hz: int,
    detectors: Iterable[str] | None = None,
    store_content_for: tuple[str, ...] = (),
) -> tuple[Observed, ...]:
    with tempfile.TemporaryDirectory() as folder:
        meta = write_scene(Path(folder), "scene", iq, centre_hz, rate_hz)
        with Reader(Path(folder), meta) as reader:
            examiner = Examiner(
                reader,
                only=detectors,
                taxonomy=load().uncapped(),
                store_content_for=store_content_for,
            )
            return examiner.run().observations


def search(iq: NDArray[np.complex64], centre_hz: int, rate_hz: int) -> list[Candidate]:
    """What the search finds in a scene, before anything is examined or named."""
    with tempfile.TemporaryDirectory() as folder:
        meta = write_scene(Path(folder), "scene", iq, centre_hz, rate_hz)
        with Reader(Path(folder), meta) as reader:
            return find(make_survey(reader))


def one(
    type_id: str,
    snr_db: float = 20.0,
    seconds: float | None = None,
    seed: int = 1,
    detectors: Iterable[str] | None = None,
    rate_hz: int = 2_400_000,
) -> tuple[Observed | None, tuple[Observed, ...]]:
    """Place one signal of a type in noise. Returns the observation on top of it, and all of them."""
    generator = generators()[type_id]
    rate_hz = max(rate_hz, generator.min_rate_hz)
    rng = np.random.default_rng(seed)
    low, high = generator.band_hz
    hz = low + round(rng.uniform(0, high - low) / generator.raster_hz) * generator.raster_hz
    seconds = max(seconds or 0.0, generator.min_seconds, 1.0)
    centre = hz - round(rng.uniform(-0.25, 0.25) * rate_hz) if generator.width_hz < 4e5 else hz
    placed = [Placement(generator, hz, snr_db)]
    everything = analyse(placed, centre, seconds, seed, rate_hz, detectors)
    middle = hz + generator.offset_hz
    near = [
        o for o in everything if o.candidate.low_hz - 2000 <= middle <= o.candidate.high_hz + 2000
    ]
    near.sort(key=lambda o: (o.named.certainty, o.candidate.snr_db), reverse=True)
    return (near[0] if near else None), everything
