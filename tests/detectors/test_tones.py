"""Signalling tones, on generated signals."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.channel import Channel
from airsweeper.detectors import tones as module
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence

DETECTORS = ["selcall", "dtmf"]
OTHERS = ["tetra-down", "tetra-up", "pocsag", "flex", "ermes"]
TYPES = ["dtmf", "zvei", "ccir", "eea"]


@pytest.mark.parametrize("type_id", TYPES)
@pytest.mark.parametrize("snr_db", [20.0, 10.0])
def test_named_and_only_counted(type_id: str, snr_db: float) -> None:
    seen = assert_named(type_id, Certainty.MEASURED, snr_db, detectors=DETECTORS)
    assert seen.named.type == type_id
    found = evidence(seen, type_id)
    assert found is not None
    assert set(found.facts) == {"tones"}
    assert found.content == ()


def test_tones_on_am() -> None:
    call = generators()["zvei"]

    def make(rng: np.random.Generator, seconds: float) -> IQ:
        plain = call.make(rng, seconds)
        audio = np.angle(plain[1:] * np.conj(plain[:-1])) * call.rate_hz / (2 * np.pi * 2500)
        return unit((1 + 0.8 * audio).astype(np.complex64))

    placed = [Placement(Generator("am", call.rate_hz, 6_000, (0, 0), make), 125_100_000, 20.0)]
    seen = analyse(placed, 125_000_000, 2.0, detectors=DETECTORS)
    assert [f.evidence.type for o in seen for f in o.findings if f.evidence] == ["zvei"]


def test_a_melody_is_not_a_call() -> None:
    """Pure tones in turn, at the right frequencies but held for the wrong time."""

    def make(rng: np.random.Generator, seconds: float) -> IQ:
        notes = rng.choice([1060, 1160, 1270, 1400, 1530], round(seconds / 0.15) + 1).astype(float)
        hz = np.repeat(notes, 7_200)[: round(seconds * 48_000)]
        return fm(2000 * np.sin(2 * np.pi * np.cumsum(hz) / 48_000), 48_000)

    placed = [Placement(Generator("melody", 48_000, 8_000, (0, 0), make), 433_100_000, 20.0)]
    seen = analyse(placed, 433_000_000, 3.0, detectors=DETECTORS)
    assert seen
    assert not [f for o in seen for f in o.findings]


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
