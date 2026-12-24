"""Generated high-index binary FSK only. No checksum is assumed."""

from __future__ import annotations

import numpy as np
import pytest
from scipy import signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.detectors.fast_pair import FastPair
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.synth.base import IQ
from airsweeper.synth.fast_pair import bursts
from tests.harness import assert_named, evidence


@pytest.mark.parametrize("snr", [20, 30])
def test_named(snr: int) -> None:
    key = FastPair.types[0]
    observed = assert_named(key, Certainty.MEASURED, snr_db=snr, detectors=["fast-pair"])
    hit = evidence(observed, key)
    assert hit and hit.certainty == Certainty.MEASURED
    assert not hit.facts and not hit.content


def measure(x: IQ, fs: int = 614400) -> bool:
    spans = (Span(0, len(x) / fs),)
    candidate = Candidate(0, -80000, 80000, 0, 20, -30, 1, spans)
    channel = Channel(candidate, fs, x, spans, 0.0001)
    return bool(list(FastPair().examine(channel, Context(0, fs, channel.seconds))))


@pytest.mark.parametrize("rate", [250000, 500000, 614400])
def test_fractional_clock_and_controls(rate: int) -> None:
    rng = np.random.default_rng(61)
    x = signal.resample_poly(bursts(rng, 0.55), rate, 614400)
    noise = (rng.normal(size=x.size) + 1j * rng.normal(size=x.size)).astype("c8")
    x = (x * np.exp(2j * np.pi * 1600 * np.arange(len(x)) / rate) + 0.08 * noise).astype("c8")
    assert measure(x, rate)
    assert not measure(noise, rate)
    assert not measure(rng.permutation(x), rate)
    shifted = x * np.exp(2j * np.pi * 0.42 * np.arange(len(x)))
    assert not measure(shifted.astype("c8"), rate)


def test_require_distinct_halves_and_repetition() -> None:
    rng = np.random.default_rng(8)
    assert not measure(bursts(rng, 0.12))
    assert not measure(bursts(rng, 1, unique=True))
    assert not measure(bursts(rng, 1, uniform=True))
    assert not measure(bursts(rng, 1, deviation=32000))


def test_separate_from_checked_short_range_format() -> None:
    from airsweeper.synth import generators

    gen = generators()["cc-76800"]
    assert not measure(gen.make(np.random.default_rng(16), 1), int(gen.rate_hz))
