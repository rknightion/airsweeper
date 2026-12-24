"""Only generated transmissions, including bad check and adjacent controls."""

from __future__ import annotations

import numpy as np
import pytest
from scipy import signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.detectors.cc50 import Cc50
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.synth.base import IQ
from airsweeper.synth.cc50 import make
from tests.harness import assert_named, evidence


def test_named() -> None:
    observed = assert_named("cc-50000", Certainty.DECODED, detectors=["cc50"])
    hit = evidence(observed, "cc-50000")
    assert hit and hit.certainty == Certainty.DECODED and not hit.content
    assert list(hit.facts) == ["frames"]


def count(x: IQ, fs: int) -> int:
    spans = (Span(0, len(x) / fs),)
    candidate = Candidate(0, -60000, 60000, 0, 20, -30, 1, spans)
    c = Channel(candidate, fs, x, spans, 0.001)
    return sum(int(e.facts["frames"]) for e in Cc50().examine(c, Context(0, fs, c.seconds)))


@pytest.mark.parametrize("rate", [250000, 400000, 500000])
def test_controls(rate: int) -> None:
    rng = np.random.default_rng(182)

    def render(**kw: bool) -> IQ:
        return signal.resample_poly(make(rng, 1, **kw), rate, 400000)

    x = render()
    noise = (rng.normal(size=x.size) + 1j * rng.normal(size=x.size)).astype("c8")
    assert (
        count(
            (x * np.exp(2j * np.pi * 2250 * np.arange(len(x)) / rate) + 0.07 * noise).astype("c8"),
            rate,
        )
        == 5
    )
    assert not count(render(bad=True), rate)
    assert not count(render(repeat=False), rate)
    assert not count(render(extra=True), rate)
    assert not count(noise, rate)
    assert not count(rng.permutation(x), rate)
    assert not count((x * np.exp(0.75j * np.pi * np.arange(len(x)))).astype("c8"), rate)


def test_adjacent_frame_count() -> None:
    frame = np.trim_zeros(make(np.random.default_rng(7), 0.1))
    x = np.pad(np.tile(frame, 2), 12000)
    assert count(x, 400000) == 2
    assert count(np.tile(x, 34), 400000) == 64
