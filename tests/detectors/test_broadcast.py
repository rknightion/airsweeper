"""Broadcast FM and RDS, on synthetic signals only."""

from __future__ import annotations

import numpy as np

from airsweeper.catalogue import Observed
from airsweeper.model import Certainty
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.broadcast import STATION, mono_fm
from airsweeper.synth.radar import MICROPHONE_PLAIN
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence

NAMES = ("broadcast-fm",)
OWN = {"wfm", "rds"}
CENTRE = 100_000_000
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


def test_stereo_is_measured_by_its_pilot() -> None:
    observed = assert_named("wfm", Certainty.MEASURED, detectors=NAMES)
    found = evidence(observed, "wfm")
    assert found is not None
    assert found.facts["stereo"] is True
    assert observed.named.type == "wfm"


def test_rds_is_decoded_and_keeps_the_station_name_out_of_the_facts() -> None:
    observed = assert_named("rds", Certainty.DECODED, detectors=NAMES)
    found = evidence(observed, "rds")
    assert found is not None
    assert float(found.facts["rds_blocks"]) >= 5
    assert not found.content
    assert STATION not in str(found)


def test_the_station_name_is_there_for_those_who_ask() -> None:
    place = Placement(generators()["rds"], CENTRE + 300_000, 25.0)
    seen = analyse([place], CENTRE, 1.5, detectors=NAMES, store_content_for=("wfm",))
    texts = [t for o in seen for f in o.findings if f.evidence for t in f.evidence.content]
    assert texts == [STATION]


def test_mono_is_only_likely() -> None:
    mono = Generator("wfm", 480_000.0, 150_000.0, (0, 0), mono_fm)
    seen = analyse([Placement(mono, CENTRE + 300_000, 20.0)], CENTRE, 1.0, detectors=NAMES)
    assert _surest(seen) == Certainty.LIKELY


def test_noise_gives_nothing() -> None:
    assert _surest(analyse([], CENTRE, 2.0, detectors=NAMES)) == Certainty.UNKNOWN


def test_other_signals_are_not_broadcast() -> None:
    others = [g for g in generators().values() if g.type not in OWN and g.type != "radar-l"]
    others = [g for g in others if g.width_hz > 20_000]
    others += [MICROPHONE_PLAIN, *PLAIN]
    places = [Placement(g, CENTRE - 900_000 + 230_000 * i, 20.0) for i, g in enumerate(others[:8])]
    seen = analyse(places, CENTRE, 1.0, detectors=NAMES)
    assert len(seen) >= len(places)
    assert _surest(seen) < Certainty.MEASURED
