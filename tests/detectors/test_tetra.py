"""TETRA, on generated signals."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.channel import Channel
from airsweeper.detectors import tetra as module
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.synth import generators
from airsweeper.synth import tetra as synth
from airsweeper.synth.base import IQ, Bits, Generator, fm, random_bits, speech, unit
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence

DETECTORS = ["tetra"]
OTHERS = ["pocsag", "flex", "ermes", "dtmf", "zvei", "ccir", "eea"]


def test_base_station_is_decoded_and_its_network_kept_back() -> None:
    seen = assert_named("tetra-down", Certainty.DECODED, seconds=4.0, detectors=DETECTORS)
    found = evidence(seen, "tetra-down")
    assert found is not None
    assert set(found.facts) == {"bursts"}


def test_base_station_in_one_second() -> None:
    assert_named("tetra-down", Certainty.MEASURED, detectors=DETECTORS)


def test_bad_checksums_are_not_decoded(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(0)

    def spoilt(*fields: int) -> Bits:
        return random_bits(rng, 120)

    monkeypatch.setattr(synth, "_sync_block", spoilt)
    seen = assert_named("tetra-down", Certainty.MEASURED, seconds=4.0, detectors=DETECTORS)
    assert seen.named.certainty == Certainty.MEASURED


@pytest.mark.parametrize("snr_db", [20.0, 10.0])
def test_radio(snr_db: float) -> None:
    seen = assert_named("tetra-up", Certainty.MEASURED, snr_db, detectors=DETECTORS)
    found = evidence(seen, "tetra-up")
    assert found is not None
    assert found.facts["slots"] == 1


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
    seen = analyse(placed, 433_000_000, 3.0, detectors=DETECTORS)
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
