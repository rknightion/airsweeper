"""LRPT, Inmarsat-C, Iridium and 406 MHz beacons, on synthetic signals only."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.catalogue import Observed
from airsweeper.model import Certainty
from airsweeper.synth import generators, satellite
from airsweeper.synth.base import (
    IQ,
    Generator,
    fm,
    gfsk,
    random_bits,
    rrc_taps,
    shape,
    speech,
    tdma,
    unit,
)
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence

OWN = ("lrpt", "inmarsat-c", "iridium", "beacon-406")
RATE = 48_000.0


def _fm_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(3_000 * speech(rng, round(seconds * RATE), RATE), RATE)


def _am_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return unit(1 + 0.8 * speech(rng, round(seconds * RATE), RATE).astype(complex))


def _carrier(rng: np.random.Generator, seconds: float) -> IQ:
    return np.ones(round(seconds * RATE), np.complex64)


PLAIN = (
    Generator("fm", RATE, 9_000.0, (0, 0), _fm_voice),
    Generator("am", RATE, 6_000.0, (0, 0), _am_voice),
    Generator("carrier", RATE, 200.0, (0, 0), _carrier),
)


def _surest(observations: tuple[Observed, ...]) -> Certainty:
    assert not [f.error for o in observations for f in o.findings if f.error]
    found = [f.evidence.certainty for o in observations for f in o.findings if f.evidence]
    return max(found, default=Certainty.UNKNOWN)


def _qpsk(rng: np.random.Generator, seconds: float, symbols: int) -> IQ:
    turns = rng.integers(0, 4, round(seconds * symbols) + 1)
    iq = shape(np.exp(0.5j * np.pi * turns), 8, rrc_taps(8, 0.4))
    return unit(iq[: round(seconds * symbols * 8)])


def _plain_qpsk(rng: np.random.Generator, seconds: float) -> IQ:
    return _qpsk(rng, seconds, 72_000)


def _bursts(rng: np.random.Generator, seconds: float) -> IQ:
    """Iridium's rate and frame, without its unique word."""
    return tdma(_qpsk(rng, seconds, 25_000), 200_000, 0.0083, 0.09)


def _msk(rng: np.random.Generator, seconds: float) -> IQ:
    """Squared, this has the same two lines as LRPT."""
    bits = random_bits(rng, round(seconds * 144_000) + 1)
    return gfsk(bits, 4, 576_000, 36_000, 0.5)[: round(seconds * 576_000)]


def _bpsk(rng: np.random.Generator, seconds: float) -> IQ:
    """Inmarsat-C's rate, without its unique word."""
    levels = random_bits(rng, round(seconds * 1_200) + 1) * 2.0 - 1.0
    iq = shape(levels, 40, rrc_taps(40, 0.6)).astype(complex)
    return unit(iq[: round(seconds * RATE)])


LOOKALIKES = {
    137_500_000: (
        Generator("qpsk", 576_000.0, 90_000.0, (0, 0), _plain_qpsk),
        Generator("msk", 576_000.0, 150_000.0, (0, 0), _msk),
    ),
    1_540_000_000: (Generator("bpsk", RATE, 1_600.0, (0, 0), _bpsk),),
    1_621_000_000: (Generator("bursts", 200_000.0, 30_000.0, (0, 0), _bursts),),
}


@pytest.mark.parametrize(
    ("type_id", "aim"),
    [
        ("lrpt", Certainty.MEASURED),
        ("inmarsat-c", Certainty.MEASURED),
        ("iridium", Certainty.MEASURED),
        ("beacon-406", Certainty.DECODED),
    ],
)
def test_each_type_is_named(type_id: str, aim: Certainty) -> None:
    rate = 600_000 if type_id == "inmarsat-c" else 2_400_000
    assert_named(type_id, aim, detectors=OWN, rate_hz=rate)


def test_the_faster_weather_signal_is_told_apart() -> None:
    place = Placement(satellite.LRPT_80K, 137_900_000, 20.0)
    seen = analyse([place], 137_700_000, 1.0, detectors=OWN)
    rates = [f.evidence.facts["rate"] for o in seen for f in o.findings if f.evidence]
    assert rates == [80_000]


def test_a_beacon_shows_its_kind_and_nothing_that_identifies_it() -> None:
    place = Placement(satellite.BEACON_SHORT, 406_040_000, 20.0)
    seen = analyse([place], 406_300_000, 1.0, detectors=OWN, store_content_for=OWN)
    found = max((e for o in seen if (e := evidence(o, "beacon-406"))), key=lambda e: e.certainty)
    assert found.certainty == Certainty.DECODED
    assert found.facts == {"message": "short", "self_test": True, "bursts": 1, "carries": "data"}
    assert not found.content


@pytest.mark.parametrize("centre", [137_500_000, 406_050_000, 1_540_000_000, 1_621_000_000])
def test_noise_gives_nothing(centre: int) -> None:
    assert _surest(analyse([], centre, 1.0, detectors=OWN)) == Certainty.UNKNOWN


@pytest.mark.parametrize("centre", LOOKALIKES)
def test_lookalikes_and_other_families_give_nothing(centre: int) -> None:
    every = generators()
    narrow = [every["cw"], every["rtty"], every["sstv"], *PLAIN]
    places = [Placement(g, centre - 240_000 + 40_000 * i, 20.0) for i, g in enumerate(narrow)]
    places += [Placement(g, centre + 110_000, 20.0) for g in LOOKALIKES[centre][:1]]
    places += [Placement(g, centre + 330_000, 20.0) for g in LOOKALIKES[centre][1:]]
    slow = centre == 1_540_000_000  # only narrow signals here, but they need longer
    if not slow:
        places.append(Placement(every["radio-mic"], centre - 420_000, 20.0))
        places.append(Placement(every["wfm"], centre + 620_000, 20.0))
    seen = analyse(
        places,
        centre,
        4.5 if slow else 1.0,
        detectors=OWN,
        rate_hz=600_000 if slow else 2_400_000,
    )
    # cw and the carrier are too narrow to be found in so short a time
    assert len(seen) >= len(places) - 2
    assert _surest(seen) < Certainty.MEASURED


def test_voice_in_the_beacon_band_is_not_a_beacon() -> None:
    placed = [Placement(g, 406_020_000 + 25_000 * i, 20.0) for i, g in enumerate(PLAIN)]
    seen = analyse(placed, 406_300_000, 2.0, detectors=OWN)
    assert len(seen) >= 3
    assert _surest(seen) < Certainty.MEASURED
