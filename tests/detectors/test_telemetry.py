"""Only synthetic transmissions, including deliberately broken frames."""

from __future__ import annotations

from dataclasses import replace
from functools import partial

import numpy as np
import pytest

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.detectors.hdlc import checked_frames
from airsweeper.detectors.telemetry import Telemetry
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.synth import generators, telemetry
from airsweeper.synth.base import bits_of
from airsweeper.synth.hdlc import frame
from airsweeper.synth.scene import Placement, mix
from airsweeper.synth.srd import repeat
from tests import harness


@pytest.mark.parametrize("name", ["wize-ld1200", "pn9-2400", "telemetry-4fsk"])
def test_telemetry_through_search(name: str) -> None:
    certainty = Certainty.MEASURED if name == "pn9-2400" else Certainty.DECODED
    seen = harness.assert_named(name, certainty, rate_hz=400_000, detectors=["telemetry"])
    evidence = harness.evidence(seen, name)
    assert evidence and evidence.certainty == certainty
    assert not evidence.content and int(evidence.facts["frames"]) >= 1
    if name == "wize-ld1200":
        assert evidence.facts == {"frames": 1, "bytes": 63, "blocks": 9, "check": "LDPC and CRC-8"}
    elif name == "pn9-2400":
        assert evidence.facts == {"frames": 1, "bits": 5360, "errors": 0}
    else:
        assert set(evidence.facts) == {"frames", "bytes", "check"}
        assert evidence.facts["bytes"] == 26 and evidence.facts["check"] == "CRC-16/X-25"


def _channel(
    name: str,
    error: float,
    length: int,
    fault: str = "",
    deviation: float = 1.0,
    gaussian: bool = False,
) -> Channel:
    gen = generators()[name]
    if name == "telemetry-4fsk":
        make = partial(
            telemetry.four_level, fault=fault, length=length, deviation=deviation, gaussian=gaussian
        )
    else:
        burst = (
            partial(telemetry.wize, length=length, fault=fault)
            if name == "wize-ld1200"
            else partial(telemetry.pn9, fault=fault)
        )
        make = partial(repeat, rate_hz=48000, burst=burst, pause_s=(3.0, 3.0))
    wave = replace(gen, rate_hz=gen.rate_hz * (1 + error), make=make)
    seconds = gen.min_seconds
    spans = (Span(0, seconds),)
    candidate = Candidate(0, -6000, 6000, 0, 24, -30, 1, spans)
    places = [] if fault == "noise" else [Placement(wave, 940, 24)]
    iq = mix(places, 0, 25000, seconds, np.random.default_rng(12))
    return Channel(candidate, 25000, iq, spans, 1e-4)


@pytest.mark.parametrize("error", [-0.01, 0.0, 0.01])
@pytest.mark.parametrize(
    ("name", "length"),
    [("wize-ld1200", 51), ("wize-ld1200", 63), ("pn9-2400", 5360), ("telemetry-4fsk", 255)],
)
def test_full_frames_with_clock_and_carrier_error(name: str, length: int, error: float) -> None:
    channel = _channel(name, error, length)
    (hit,) = Telemetry().examine(channel, Context(0, 25000, channel.seconds))
    assert hit.type == name and not hit.content
    if name == "pn9-2400":
        assert hit.facts["bits"] == length and hit.facts["errors"] == 0
    else:
        assert hit.facts["bytes"] == length + (2 if name == "telemetry-4fsk" else 0)


@pytest.mark.parametrize(
    ("name", "fault"),
    [
        ("wize-ld1200", "crc"),
        ("wize-ld1200", "midamble"),
        ("wize-ld1200", "parity"),
        ("pn9-2400", "order"),
        ("pn9-2400", "tail"),
        ("telemetry-4fsk", "fcs"),
        ("wize-ld1200", "noise"),
        ("pn9-2400", "noise"),
        ("telemetry-4fsk", "noise"),
    ],
)
def test_wrong_signal_and_noise(name: str, fault: str) -> None:
    channel = _channel(name, 0.005, 63, fault)
    assert not list(Telemetry().examine(channel, Context(0, 25000, channel.seconds)))


def test_closing_flag_cannot_supply_the_last_stuffed_zero() -> None:
    flag = bits_of(0x7E, 8)
    body = frame(b"\x29\x00")  # The FCS ends in five ones.
    assert body[-6:].tolist() == [1, 1, 1, 1, 1, 0]
    assert list(checked_frames(np.concatenate([flag, body, flag]), 4, 2048))
    assert not list(checked_frames(np.concatenate([flag, body[:-1], flag]), 4, 2048))


@pytest.mark.parametrize("samples", [0, 1, 2000])
def test_short_input(samples: int) -> None:
    channel = _channel("wize-ld1200", 0.0, 63)
    channel.iq = channel.iq[:samples]
    assert not list(Telemetry().examine(channel, Context(0, 25000, channel.seconds)))


@pytest.mark.parametrize("deviation", [0.8, 1.2])
def test_four_level_tone_spacing(deviation: float) -> None:
    channel = _channel("telemetry-4fsk", 0.005, 255, deviation=deviation)
    (hit,) = Telemetry().examine(channel, Context(0, 25000, channel.seconds))
    assert hit.type == "telemetry-4fsk" and hit.facts["bytes"] == 257


@pytest.mark.parametrize("seed", [10001, 10002, 10003, 10004])
def test_weak_four_level_frames(seed: int) -> None:
    seen = harness.assert_named(
        "telemetry-4fsk", Certainty.DECODED, snr_db=10, seed=seed, detectors=["telemetry"]
    )
    hit = harness.evidence(seen, "telemetry-4fsk")
    assert hit and hit.facts["bytes"] == 26


@pytest.mark.parametrize("gaussian", [False, True])
def test_count_short_frames_once_across_pulse_shapes(gaussian: bool) -> None:
    # Nine two-byte bodies fit in a second. Each has two more bytes of FCS.
    channel = _channel("telemetry-4fsk", 0, 2, gaussian=gaussian)
    (hit,) = Telemetry().examine(channel, Context(0, 25000, channel.seconds))
    assert hit.facts == {"frames": 9, "bytes": 4, "check": "CRC-16/X-25"}


@pytest.mark.parametrize("gaussian", [False, True])
def test_both_pulse_shapes_in_noise(gaussian: bool) -> None:
    rng = np.random.default_rng(22)
    channel = _channel("telemetry-4fsk", 0, 24)
    wave = replace(
        generators()["telemetry-4fsk"], make=partial(telemetry.four_level, gaussian=gaussian)
    )
    channel.iq = mix([Placement(wave, 940, 10)], 0, 25000, channel.seconds, rng)
    (hit,) = Telemetry().examine(channel, Context(0, 25000, channel.seconds))
    assert hit.facts["bytes"] == 26


@pytest.mark.parametrize(("name", "field"), [("ffsk-3b28", "frames"), ("pulse-12", "repeats")])
def test_unchecked_patterns(name: str, field: str) -> None:
    observed = harness.assert_named(
        name, Certainty.MEASURED, rate_hz=400_000, detectors=["telemetry"]
    )
    hit = harness.evidence(observed, name)
    assert hit and hit.certainty == Certainty.MEASURED and set(hit.facts) == {field}
    maker = telemetry.ffsk if name == "ffsk-3b28" else telemetry.pulse_train
    wrong = partial(repeat, rate_hz=48_000, burst=partial(maker, bad=True), pause_s=(1, 1))
    valid = generators()[name]
    for error in (-0.01, 0, 0.01):
        for wave in (None, valid, replace(valid, make=wrong)):
            places = (
                [Placement(replace(wave, rate_hz=wave.rate_hz * (1 + error)), 650, 20)]
                if wave
                else []
            )
            spans = (Span(0, 1),)
            candidate = Candidate(0, -5500, 5500, 0, 24, -30, 1, spans)
            iq = mix(places, 0, 50000, 1, np.random.default_rng(90))
            channel = Channel(candidate, 50000, iq, spans, 0.0001)
            found = list(Telemetry().examine(channel, Context(0, 50000, 1)))
            assert [e.type for e in found] == ([name] if wave is valid else [])
