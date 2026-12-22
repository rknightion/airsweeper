"""POCSAG, FLEX and ERMES, on generated signals."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from airsweeper.channel import Channel
from airsweeper.detectors import paging as module
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named

DETECTORS = ["pocsag", "flex", "ermes"]
OTHERS = ["tetra-down", "tetra-up", "dtmf", "zvei", "ccir", "eea"]
AIMS = {
    "pocsag": Certainty.DECODED,
    "flex": Certainty.DECODED,
    "ermes": Certainty.MEASURED,
}


@pytest.mark.parametrize("type_id", AIMS)
@pytest.mark.parametrize("snr_db", [20.0, 10.0])
def test_named_at_its_aim(type_id: str, snr_db: float) -> None:
    seen = assert_named(type_id, AIMS[type_id], snr_db, detectors=DETECTORS)
    assert {f.evidence.type for f in seen.findings if f.evidence} == {type_id}
    assert not any(f.evidence.content for f in seen.findings if f.evidence)


def _inverted(type_id: str) -> Generator:
    plain = generators()[type_id]
    return replace(plain, make=lambda rng, seconds: np.conj(plain.make(rng, seconds)))


def test_either_polarity() -> None:
    placed = [
        Placement(_inverted(type_id), 433_100_000 + 100_000 * n, 20.0)
        for n, type_id in enumerate(AIMS)
    ]
    seen = analyse(placed, 433_000_000, 3.0, detectors=DETECTORS)
    named = {o.named.type: o.named.certainty for o in seen}
    assert named == AIMS


def test_text_is_read_when_wanted() -> None:
    placed = [Placement(generators()["pocsag"], 433_100_000, 20.0)]
    seen = analyse(placed, 433_000_000, 6.0, detectors=DETECTORS, store_content_for=("pocsag",))
    (found,) = [f.evidence for o in seen for f in o.findings if f.evidence]
    text = " ".join(found.content)
    assert "TEST1 CALL 5550142" in text
    assert "5550143" in text


def _fm(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(speech(rng, round(seconds * 48_000), 48_000) * 2500, 48_000)


def _am(rng: np.random.Generator, seconds: float) -> IQ:
    audio = speech(rng, round(seconds * 48_000), 48_000)
    return unit((1 + 0.8 * audio).astype(np.complex64))


def _carrier(rng: np.random.Generator, seconds: float) -> IQ:
    return np.ones(round(seconds * 48_000), np.complex64)


PLAIN = [
    Generator("fm", 48_000, 7_000, (0, 0), _fm),
    Generator("am", 48_000, 6_000, (0, 0), _am),
    Generator("carrier", 48_000, 1_000, (0, 0), _carrier),
]


def test_nothing_on_other_signals() -> None:
    others = [generators()[name] for name in OTHERS] + PLAIN
    placed = [
        Placement(generator, 433_000_000 + 100_000 * (n - len(others) // 2) + 20_000, 20.0)
        for n, generator in enumerate(others)
    ]
    seen = analyse(placed, 433_000_000, 2.0, detectors=DETECTORS)
    assert len(seen) >= len(others)
    assert not [f for o in seen for f in o.findings]


def test_nothing_on_noise() -> None:
    """Noise makes no candidates, so give the detectors a channel of it directly."""
    rng = np.random.default_rng(3)
    for rate, width in ((25_000, 12_000), (50_000, 22_000)):
        whole = (Span(0.0, 20.0),)
        iq = rng.standard_normal((20 * rate, 2), np.float32).view(np.complex64)[:, 0]
        candidate = Candidate(0, 0, width, width // 2, 5.0, -60.0, 1.0, whole)
        for detector in module.DETECTORS:
            channel = Channel(candidate, rate, iq, whole, 2.0)
            assert not list(detector.examine(channel, Context(0, 2_400_000, 20.0)))
