"""Runs one detector over a generated scene, through the real survey, candidate search and channeliser."""

from __future__ import annotations

import tempfile
from collections.abc import Iterable
from pathlib import Path

import numpy as np

from airsweeper.catalogue import Observed
from airsweeper.examine import Examiner
from airsweeper.model import Certainty, Evidence
from airsweeper.sigmf import Reader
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
    rng = np.random.default_rng(seed)
    low, high = generator.band_hz
    hz = round(rng.uniform(low, high)) if high > low else low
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


def evidence(observed: Observed | None, type_id: str) -> Evidence | None:
    """The best evidence for a type (or a child of it) on an observation."""
    if observed is None:
        return None
    kept = [
        f.evidence
        for f in observed.findings
        if f.evidence and load().is_a(f.evidence.type, type_id)
    ]
    return max(kept, key=lambda e: (e.certainty, e.score), default=None)


def assert_named(
    type_id: str,
    certainty: Certainty,
    snr_db: float = 20.0,
    seconds: float | None = None,
    seed: int = 1,
    detectors: Iterable[str] | None = None,
    rate_hz: int = 2_400_000,
) -> Observed:
    """The signal is found, and named at least this surely."""
    observed, everything = one(type_id, snr_db, seconds, seed, detectors, rate_hz)
    assert observed is not None, f"nothing found; {len(everything)} other observations"
    errors = [f"{f.detector}: {f.error}" for f in observed.findings if f.error]
    assert not errors, errors
    named = observed.named
    assert named.type is not None, f"unknown; {observed.candidate.width_hz} Hz wide"
    assert load().is_a(named.type, type_id), f"named {named}"
    assert named.certainty >= certainty, f"named {named}"
    return observed
