"""All signals are generated. None of these formats has a frame check."""

from __future__ import annotations

import numpy as np
import pytest
from scipy import signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.detectors.burst_formats import BurstFormats
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.synth import generators
from airsweeper.synth.base import IQ
from airsweeper.synth.burst_formats import framed, pairs, ppm
from tests.harness import assert_named, evidence


@pytest.mark.parametrize("key", BurstFormats.types)
def test_measured_only(key: str) -> None:
    observed = assert_named(key, Certainty.MEASURED, detectors=["burst-formats"])
    found = evidence(observed, key)
    assert found and found.certainty == Certainty.MEASURED
    assert not found.facts and not found.content


def measure(iq: IQ, rate: int, width: int) -> list[str]:
    spans = (Span(0, len(iq) / rate),)
    candidate = Candidate(0, -width // 2, width // 2, 0, 20, -30, 1, spans)
    channel = Channel(candidate, rate, iq, spans, 0.0001)
    return [hit.type for hit in BurstFormats().examine(channel, Context(0, rate, channel.seconds))]


@pytest.mark.parametrize("size", [24, 36])
def test_require_three_equal_rows(size: int) -> None:
    rng = np.random.default_rng(42)
    for copies, shuffle in [(2, False), (4, True)]:
        assert not measure(ppm(rng, 1, size=size, copies=copies, shuffle=shuffle), 100000, 10000)


def test_require_both_clocks_and_timing() -> None:
    rng = np.random.default_rng(51)
    assert not measure(pairs(rng, 2, delay=0.06), 25000, 10000)
    assert not measure(pairs(rng, 0.55), 25000, 10000)


def test_require_length_and_sync() -> None:
    rng = np.random.default_rng(19)
    assert not measure(framed(rng, 1, sync=0x2DD5), 240000, 75000)
    assert not measure(framed(rng, 1, extra=2), 240000, 75000)


@pytest.mark.parametrize("key", BurstFormats.types)
def test_controls(key: str) -> None:
    rng = np.random.default_rng(123)
    gen = generators()[key]
    rate = int(gen.rate_hz)
    iq = gen.make(rng, 1.5)
    noise = (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size)).astype(np.complex64)
    assert measure(iq + noise * 0.03, rate, int(gen.width_hz)) == [key]
    assert not measure(rng.permutation(iq), rate, int(gen.width_hz))
    assert not measure(noise, rate, int(gen.width_hz))
    shifted = iq * np.exp(2j * np.pi * 0.48 * np.arange(iq.size))
    cut = signal.fftconvolve(shifted, signal.firwin(151, gen.width_hz * 0.55, fs=rate), mode="same")
    assert not measure((cut + 0.025 * noise).astype(np.complex64), rate, int(gen.width_hz))


@pytest.mark.parametrize("delay,expected", [(0.5, True), (0.4, False), (0.8, False)])
def test_pairs_across_channel_pieces(delay: float, expected: bool) -> None:
    rate = 25000
    wave = pairs(np.random.default_rng(71), 1.3)
    # In the last case concatenation would falsely put the pairs 500 ms apart.
    first = 0.5 if delay == 0.8 else 0.2
    cut = np.concatenate([wave[: round(rate * first)], wave[rate // 2 : rate // 2 + rate // 5]])
    spans = (Span(22, 22 + first), Span(22 + delay, 22.2 + delay))
    candidate = Candidate(0, -5500, 5500, 0, 20, -30, 0.1, spans)
    ch = Channel(candidate, rate, cut, spans, 0.0001)
    found = [e.type for e in BurstFormats().examine(ch, Context(0, rate, 30))]
    assert ("fsk-pairs" in found) == expected


@pytest.mark.parametrize("seed", [20001, 20002, 20004, 20102])
def test_length_burst_with_split_tones(seed: int) -> None:
    observed = assert_named(
        "fsk-length-30k", Certainty.MEASURED, seed=seed, detectors=["burst-formats"]
    )
    assert observed.candidate.width_hz > 50000
