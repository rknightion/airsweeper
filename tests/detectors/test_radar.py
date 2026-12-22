"""Long-range radar and wireless microphones, on synthetic signals only."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.catalogue import Observed
from airsweeper.model import Certainty
from airsweeper.synth import generators, radar
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.broadcast import mono_fm
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence

NAMES = ("radar-l", "radio-mic")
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


def _random_pulses(rng: np.random.Generator, seconds: float) -> IQ:
    """Pulses as long as a radar's, at random times."""
    out = np.zeros(round(seconds * 2e6), np.complex64)
    for at in np.cumsum(rng.exponential(0.003, round(seconds / 0.003))):
        out[round(at * 2e6) : round(at * 2e6) + 180] = 1
    return out


def test_radar_is_measured_with_its_pulse_and_repeat_rate() -> None:
    observed = assert_named("radar-l", Certainty.MEASURED, detectors=NAMES)
    found = evidence(observed, "radar-l")
    assert found is not None
    assert found.facts["pulse"] == pytest.approx(88.8, rel=0.1)
    assert found.facts["repeat"] == pytest.approx(301, rel=0.02)
    assert found.facts["staggered"] is True


def test_steady_pulses_are_not_called_staggered() -> None:
    place = Placement(radar.RADAR_STEADY, 1_300_200_000, 20.0)
    seen = analyse([place], 1_300_000_000, 1.0, detectors=NAMES)
    facts = [f.evidence.facts for o in seen for f in o.findings if f.evidence]
    assert facts
    assert facts[0]["staggered"] is False
    assert facts[0]["repeat"] == pytest.approx(380, rel=0.01)


def test_a_microphone_is_measured_by_its_pilot() -> None:
    observed = assert_named("radio-mic", Certainty.MEASURED, detectors=NAMES)
    found = evidence(observed, "radio-mic")
    assert found is not None
    assert found.facts["pilot"] == pytest.approx(32.768)


def test_a_microphone_without_a_pilot_is_only_likely() -> None:
    place = Placement(radar.MICROPHONE_PLAIN, 610_300_000, 20.0)
    seen = analyse([place], 610_000_000, 1.0, detectors=NAMES)
    assert _surest(seen) == Certainty.LIKELY


@pytest.mark.parametrize("centre", [610_000_000, 1_300_000_000])
def test_noise_gives_nothing(centre: int) -> None:
    assert _surest(analyse([], centre, 2.0, detectors=NAMES)) == Certainty.UNKNOWN


def test_other_signals_are_not_microphones() -> None:
    names = {"rds", "lrpt", "iridium", "rtty"}
    others = [g for g in generators().values() if g.type in names]
    others += [Generator("mono", 480_000.0, 150_000.0, (0, 0), mono_fm), *PLAIN]
    places = [Placement(g, 609_100_000 + 240_000 * i, 20.0) for i, g in enumerate(others)]
    seen = analyse(places, 610_000_000, 1.0, detectors=NAMES)
    assert len(seen) >= len(places)
    assert _surest(seen) < Certainty.MEASURED


def test_other_signals_are_not_radar() -> None:
    names = {"iridium", "lrpt", "cw"}
    others = [g for g in generators().values() if g.type in names]
    others += [*PLAIN, Generator("pulses", 2e6, 400_000.0, (0, 0), _random_pulses)]
    places = [Placement(g, 1_299_200_000 + 230_000 * i, 20.0) for i, g in enumerate(others)]
    seen = analyse(places, 1_300_000_000, 1.0, detectors=NAMES)
    assert len(seen) >= len(places) - 1
    assert _surest(seen) < Certainty.MEASURED
