"""Exercise the channel cut and the measurement on synthetic signals."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.channel import Channel
from airsweeper.detectors.alternation import Alternation
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Span
from airsweeper.synth.base import IQ, fm
from tests.harness import assert_named, evidence


def test_pulse() -> None:
    result = assert_named("alternating-pulse", Certainty.MEASURED, detectors=["alternation"])
    found = evidence(result, "alternating-pulse")
    assert found and found.certainty == Certainty.MEASURED
    assert found.facts["alternation"] == 32000


def measure(burst: IQ, split: bool = False) -> list[Evidence]:
    rng = np.random.default_rng(73)
    iq = (0.03 * (rng.normal(size=2500) + 1j * rng.normal(size=2500))).astype(np.complex64)
    iq[850 : 850 + burst.size] += burst
    spans = (Span(0, 0.002), Span(1, 1.003)) if split else (Span(0, 0.005),)
    candidate = Candidate(0, -60000, 60000, 0, 20, -20, 0.2, spans)
    channel = Channel(candidate, 500000, iq, spans, 0.0018)
    return list(Alternation().examine(channel, Context(0, 500000, 0.005)))


@pytest.mark.parametrize("length", [260, 540])
def test_one_moment(length: int) -> None:
    # Continuous FM exercises the line measurement independently of the FSK generator.
    t = np.arange(length) / 500000
    pulse = fm(34000 * np.sin(2 * np.pi * 32000 * t), 500000)
    (found,) = measure(pulse)
    assert found.certainty == Certainty.MEASURED
    assert found.facts["duration"] == pytest.approx(length / 500000, abs=0.00003)
    assert found.facts["line"] == pytest.approx(17000, abs=500)
    assert not measure(pulse, split=True)
    assert not measure(fm(34000 * np.sin(2 * np.pi * 24000 * t), 500000))
    assert not measure(np.random.default_rng(2).permutation(pulse))
    assert not measure(np.tile(pulse, 3))
    assert not measure(np.zeros_like(pulse))
