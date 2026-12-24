"""Interference is found, and is not seen where there is none."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.model import Certainty
from airsweeper.synth import generators
from airsweeper.synth.base import Generator, unit
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named

OWN = ["steady-comb", "pulsed-comb", "pulses", "carrier"]


@pytest.mark.parametrize("type_id", ["comb-steady", "comb-pulsed", "pulses", "carrier"])
@pytest.mark.parametrize("seed", [1, 2])
def test_named(type_id: str, seed: int) -> None:
    assert_named(type_id, Certainty.MEASURED, seed=seed, detectors=OWN)


def test_comb_lists_its_teeth_once() -> None:
    comb = Placement(generators()["comb-steady"], 433_920_000, 22.0)
    found = analyse([comb], 433_920_000, 2.0, detectors=OWN)
    combs = [o for o in found if o.named.type == "comb-steady"]
    assert len(combs) == 1
    assert len(combs[0].candidate.teeth) >= 18


def test_channels_on_a_raster_are_not_a_comb() -> None:
    carrier = generators()["carrier"]
    placed = [Placement(carrier, 169_400_000 + n * 50_000, 20.0) for n in range(12)]
    found = analyse(placed, 169_675_000, 2.0, detectors=OWN)
    assert {o.named.type for o in found} == {"carrier"}


def test_scattered_carriers_are_not_a_comb() -> None:
    carrier = generators()["carrier"]
    places = np.random.default_rng(5).uniform(-900_000, 900_000, 25)
    placed = [Placement(carrier, 433_000_000 + round(p), 20.0) for p in places]
    found = analyse(placed, 433_000_000, 2.0, detectors=OWN)
    assert not any(o.candidate.teeth for o in found)


def test_a_tone_on_a_carrier_is_not_a_bare_carrier() -> None:
    def make(rng: np.random.Generator, seconds: float) -> np.ndarray:
        t = np.arange(round(seconds * 48_000)) / 48_000
        return unit((1 + 0.2 * np.sin(2 * np.pi * 90 * t)).astype(np.complex64))

    tone = Generator("am", 48_000, 1000, (0, 0), make)
    # where no band plan suggests a name
    found = analyse([Placement(tone, 60_100_000, 20.0)], 60_000_000, 2.0, detectors=OWN)
    assert [o.named.type for o in found] == [None]


def test_a_transmitter_on_for_two_seconds_with_nothing_said_is_a_carrier() -> None:
    carrier = generators()["carrier"]
    placed = [Placement(carrier, 433_200_000, 20.0, start_s=2.0, seconds=2.0)]
    found = analyse(placed, 433_000_000, 6.0, detectors=["carrier"])
    assert [o.named.type for o in found] == ["carrier"]


@pytest.mark.parametrize("seed", [1, 3])
def test_ethernet_needs_the_idle_spectrum(seed: int) -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.synth.interference import ethernet

    wave = generators()["ethernet-100tx"]
    wrong = replace(wave, make=partial(ethernet, shuffled=True))
    for signal in (wave, wrong, None):
        places = [Placement(signal, 150_008_450, 12)] if signal else []
        found = analyse(
            places, 150_000_000, 0.5, seed, rate_hz=4_800_000, detectors=["steady-comb"]
        )
        hits = [o for o in found if o.named.type == "ethernet-100tx"]
        if signal is wave:
            (observed,) = hits
            assert observed.named.certainty == Certainty.MEASURED
            assert len(observed.candidate.teeth) > 50
            evidence = observed.findings[0].evidence
            assert evidence and not evidence.content
            assert float(evidence.facts["correlation"]) > 0.75
            assert evidence.facts["spacing"] == pytest.approx(61_065, abs=1)
        else:
            assert not hits
            if signal is wrong:
                assert any(o.named.type == "comb-steady" for o in found)


@pytest.mark.parametrize("line", [9805, 9803])
def test_dmr_beacon_on_an_idle_ethernet_line(line: int) -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.synth.fourfsk import dmr_beacon
    from airsweeper.synth.interference import ethernet

    waves = generators()
    idle = replace(waves["ethernet-100tx"], make=partial(ethernet, centre_line=line))
    beacon = replace(waves["dmr"], make=dmr_beacon)
    hz = 150_143_000
    found = analyse(
        [Placement(idle, hz, 4), Placement(beacon, hz, 42)],
        150_000_000,
        0.5,
        rate_hz=4_800_000,
        detectors=["steady-comb", "fourfsk"],
    )
    (comb,) = [o for o in found if o.named.type == "ethernet-100tx"]
    assert len(comb.candidate.teeth) > 50
    (signal,) = [o for o in found if o.named.type == "dmr"]
    assert signal.named.certainty == Certainty.MEASURED and not signal.inside
    assert signal.candidate.low_hz <= hz <= signal.candidate.high_hz
    # On the faint harmonic only the burst is visible. On the strong
    # harmonic the same candidate also contains a genuine steady line.
    assert (signal.candidate.centre_hz in comb.candidate.teeth) == (line == 9803)


def test_keyed_packet_on_a_steady_comb_tooth() -> None:
    hz = 150_143_000
    waves = generators()
    found = analyse(
        [
            Placement(waves["comb-steady"], hz, 20),
            Placement(waves["ook-device"], hz, 24, seconds=0.29),
        ],
        150_000_000,
        1.0,
        detectors=["steady-comb", "srd"],
    )
    (comb,) = [o for o in found if o.named.type == "comb-steady"]
    (signal,) = [o for o in found if o.named.type == "ook-device"]
    assert signal.named.certainty == Certainty.MEASURED and not signal.inside
    assert signal.candidate.centre_hz in comb.candidate.teeth


@pytest.mark.parametrize("seconds", [0.0, 0.01])
def test_truncated_beacon_and_comb(seconds: float) -> None:
    from airsweeper.synth.fourfsk import dmr_beacon
    from airsweeper.synth.interference import ethernet

    rng = np.random.default_rng(1)
    assert ethernet(rng, seconds).size == round(seconds * 4_800_000)
    assert dmr_beacon(rng, seconds).size == round(seconds * 48_000)


LOCAL = ["envelope-timing", "drifting-harmonics"]


@pytest.mark.parametrize("name", ["drifting-harmonics", "mains-pulses", "display-timing"])
def test_local_timing_does_not_hide_a_beacon(name: str) -> None:
    from dataclasses import replace

    from airsweeper.synth.fourfsk import dmr_beacon

    waves = generators()
    hz, centre, radio = (
        (40_200_000, 40_125_000, 40_000_000)
        if name == "drifting-harmonics"
        else (150_143_000, 150_000_000, 150_143_000)
    )
    beacon = replace(waves["dmr"], make=dmr_beacon)
    found = analyse(
        [Placement(waves[name], hz, 12), Placement(beacon, radio, 42)],
        centre,
        1,
        rate_hz=1_200_000,
        detectors=[*LOCAL, "fourfsk"],
    )
    (pattern,) = [o for o in found if o.named.type == name]
    (signal,) = [o for o in found if o.named.type == "dmr"]
    assert signal.named.certainty == pattern.named.certainty == Certainty.MEASURED
    assert not signal.inside and not pattern.inside
    assert signal.candidate.low_hz <= radio <= signal.candidate.high_hz
    assert signal.candidate.centre_hz in pattern.candidate.teeth
    evidence = pattern.findings[0].evidence
    assert evidence
    if name == "drifting-harmonics":
        assert evidence.facts["fundamental"] == pytest.approx(400_000, abs=50)
        assert -3.6e6 < float(evidence.facts["slope"]) < -2.4e6
    elif name == "mains-pulses":
        assert evidence.facts["rate"] == pytest.approx(50, abs=0.15)
    else:
        assert evidence.facts["rate"] == pytest.approx(60, abs=0.15)
        assert evidence.facts["line_rate"] == pytest.approx(67_500, abs=5)


@pytest.mark.parametrize(("rate", "line"), [(60, 0), (50, 56_250), (59.94, 67_432.5)])
def test_other_envelope_rates(rate: float, line: float) -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.synth.interference import display, mains

    name = "display-timing" if line else "mains-pulses"
    make = partial(display, frame_hz=rate, line_hz=line) if line else partial(mains, rate=rate)
    wave = replace(generators()[name], make=make)
    found = analyse(
        [Placement(wave, 150_143_000, 16)], 150_000_000, 1, rate_hz=1_200_000, detectors=LOCAL
    )
    (pattern,) = [o for o in found if o.named.type == name]
    evidence = pattern.findings[0].evidence
    assert evidence and evidence.facts["rate"] == pytest.approx(rate, abs=0.15)
    if line:
        assert evidence.facts["line_rate"] == pytest.approx(line, abs=5)


def test_three_sweeps_make_one_row() -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.synth.interference import harmonics

    wave = replace(generators()["drifting-harmonics"], make=partial(harmonics, count=3))
    found = analyse(
        [Placement(wave, 40_400_000, 24)], 40_350_000, 1, rate_hz=1_200_000, detectors=LOCAL
    )
    (pattern,) = [o for o in found if o.named.type == "drifting-harmonics"]
    assert len(pattern.candidate.teeth) == 3


@pytest.mark.parametrize("fault", ["single", "flat", "opposite", "slower", "unrelated", "late"])
def test_sweeps_need_one_common_clock(fault: str) -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.synth.interference import harmonics

    wave = replace(generators()["drifting-harmonics"], make=partial(harmonics, fault=fault))
    found = analyse(
        [Placement(wave, 40_200_000, 20)], 40_125_000, 1, rate_hz=1_200_000, detectors=LOCAL
    )
    assert found
    assert not any(o.findings for o in found)


def test_no_timing_on_hum_wrong_clocks_or_noise() -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.synth.interference import display, mains

    waves = generators()
    wrong = [
        replace(waves["mains-pulses"], make=partial(mains, rate=62.5)),
        replace(waves["mains-pulses"], make=partial(mains, smooth=True)),
        replace(waves["display-timing"], make=partial(display, line_hz=64_100)),
        replace(waves["display-timing"], make=partial(display, frame_hz=57)),
        None,
    ]
    for wave in wrong:
        places = [Placement(wave, 150_143_000, 20)] if wave else []
        found = analyse(places, 150_000_000, 1, rate_hz=1_200_000, detectors=LOCAL)
        assert not any(o.findings for o in found)


@pytest.mark.parametrize(
    "name", ["display-timing", "mains-pulses", "drifting-harmonics", "ethernet-100tx"]
)
@pytest.mark.parametrize("when", ["late", "early", "middle"])
def test_local_source_during_part_of_a_recording(name: str, when: str) -> None:
    hz, centre, rate, total = 150_073_000, 150_000_000, 400_000, 5.1
    if name == "drifting-harmonics":
        hz, centre, rate, total = 40_200_000, 40_125_000, 1_200_000, 1.7
    if name == "ethernet-100tx":
        hz, centre, rate, total = 150_008_450, 150_000_000, 4_800_000, 1.7
    length = 0.45 if when == "middle" else 0.8
    start = {"early": 0, "late": total - length, "middle": (total - length) / 2}[when]
    signal = Placement(generators()[name], hz, 17, start, length)
    found = analyse([signal], centre, total, rate_hz=rate, detectors=[*LOCAL, "steady-comb"])
    (pattern,) = [o for o in found if o.named.type == name]
    assert pattern.named.certainty == Certainty.MEASURED
    assert any(s.start < start + length and s.stop > start for s in pattern.candidate.spans)


def test_matching_clocks_at_different_times_are_not_one_display() -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.synth.interference import mains

    tone = replace(generators()["mains-pulses"], make=partial(mains, rate=60, smooth=True))
    found = analyse(
        [Placement(tone, 150_030_000, 18, 0, 0.6), Placement(tone, 150_097_500, 18, 0.8, 0.6)],
        150_000_000,
        1.5,
        rate_hz=400_000,
        detectors=LOCAL,
    )
    assert len(found) >= 2
    assert not any(o.findings for o in found)
