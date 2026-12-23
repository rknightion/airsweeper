"""Checks on one trial. See airsweeper.trial for how a trial runs."""

from __future__ import annotations

from collections.abc import Iterable

from airsweeper.catalogue import Observed
from airsweeper.model import Certainty, Evidence
from airsweeper.taxonomy import load
from airsweeper.trial import analyse, one

__all__ = ["analyse", "assert_named", "evidence", "one"]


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
