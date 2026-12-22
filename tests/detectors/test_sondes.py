"""Weather balloon transmitters, on generated signals only."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.detectors.sondes import DETECTORS, bch_passes, imet_packets, modem_check
from airsweeper.model import Certainty
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.scene import Placement
from airsweeper.synth.sondes import SERIAL, imet4, imet54, meisei_word
from tests.harness import analyse, assert_named, evidence

NAMES = [detector.name for detector in DETECTORS]
CENTRE = 403_000_000
RATE = 1_000_000  # frames come once a second, so scenes are long: narrow ones are quicker
LEVELS = {
    "rs41": Certainty.DECODED,
    "dfm": Certainty.DECODED,
    "m10": Certainty.DECODED,
    "m20": Certainty.DECODED,
    "lms6": Certainty.MEASURED,
    "meisei": Certainty.DECODED,
}


def fm_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(speech(rng, round(seconds * 48_000), 48_000) * 2500, 48_000)


def am_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return unit(1 + 0.8 * speech(rng, round(seconds * 48_000), 48_000) + 0j)


def carrier(rng: np.random.Generator, seconds: float) -> IQ:
    return np.ones(round(seconds * 48_000), np.complex64)


OTHERS = [
    Generator("fm-voice", 48_000, 9_000, (0, 0), fm_voice),
    Generator("am-voice", 48_000, 6_000, (0, 0), am_voice),
    Generator("carrier", 48_000, 1_000, (0, 0), carrier),
]


@pytest.mark.parametrize("type_id", LEVELS)
def test_named_at_20_db(type_id: str) -> None:
    observed = assert_named(type_id, LEVELS[type_id], detectors=NAMES, rate_hz=RATE)
    found = evidence(observed, type_id)
    assert found is not None
    assert found.content == ()
    for marker in generators()[type_id].markers:
        assert marker not in str(dict(found.facts))


@pytest.mark.parametrize(
    ("make", "certainty"), [(imet4, Certainty.DECODED), (imet54, Certainty.MEASURED)]
)
def test_both_kinds_of_imet(make, certainty: Certainty) -> None:
    kind = Generator("imet", 48_000, 9_300, (0, 0), make)
    placed = [Placement(kind, CENTRE + 200_000, 20.0)]
    everything = analyse(placed, CENTRE, 2.5, rate_hz=RATE, detectors=NAMES)
    found = [f.evidence for o in everything for f in o.findings if f.evidence]
    assert {(e.type, e.certainty) for e in found} == {("imet", certainty)}
    assert all(str(SERIAL) not in str(dict(e.facts)) for e in found)


def test_each_only_on_its_own() -> None:
    placed = [
        Placement(generators()[type_id], CENTRE - 375_000 + 140_000 * place, 20.0)
        for place, type_id in enumerate(LEVELS)
    ]
    everything = analyse(placed, CENTRE, 2.5, rate_hz=RATE, detectors=NAMES)
    for item in placed:
        near = [o for o in everything if abs(o.candidate.centre_hz - item.centre_hz) < 20_000]
        named = {f.evidence.type for o in near for f in o.findings if f.evidence}
        assert named == {item.generator.type}


def test_nothing_on_other_signals() -> None:
    families = ("ais", "ax25-1200", "aprs", "ax25-9600", "dsc-vhf")
    signals = [*OTHERS, *(generators()[type_id] for type_id in families)]
    placed = [
        Placement(signal, CENTRE - 385_000 + 105_000 * place, 20.0)
        for place, signal in enumerate(signals)
    ]
    everything = analyse(placed, CENTRE, 2.5, rate_hz=RATE, detectors=NAMES)
    assert len(everything) >= len(signals)
    assert [f for o in everything for f in o.findings] == []


def test_nothing_on_noise() -> None:
    everything = analyse([], CENTRE, 2.0, detectors=NAMES)
    assert [f for o in everything for f in o.findings] == []


def test_checks_refuse_a_wrong_bit() -> None:
    word = meisei_word(0x1234, 0xABCD)
    assert bch_passes(word)
    word[5] ^= 1
    assert not bch_passes(word)
    assert modem_check(b"TEST1") != modem_check(b"TEST2")


def test_random_bits_hold_no_imet_packet() -> None:
    bits = np.random.default_rng(1).integers(0, 2, 500_000, dtype=np.uint8)
    assert imet_packets([bits]) == 0
