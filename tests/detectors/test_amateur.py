"""CW, RTTY, PSK31, FT8 and SSTV, on synthetic signals only."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.catalogue import Observed
from airsweeper.model import Certainty
from airsweeper.synth import amateur, generators
from airsweeper.synth.base import IQ, Generator, fm, random_bits, speech, unit
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence, one

OWN = ("cw", "rtty", "psk31", "ft8", "sstv")
CENTRE = 28_500_000
RATE = 48_000.0
SLICE = 600_000  # a slow recording is enough for narrow signals, and quick to make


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


def _keyed(rng: np.random.Generator, seconds: float) -> IQ:
    """Random data on a carrier, at the speed of fast Morse."""
    bits = np.repeat(random_bits(rng, round(seconds * 20) + 1), round(RATE / 20))
    return bits[: round(seconds * RATE)].astype(np.complex64)


def _blinking(rng: np.random.Generator, seconds: float) -> IQ:
    return (np.arange(round(seconds * RATE)) / RATE % 0.5 < 0.25).astype(np.complex64)


def _remote(rng: np.random.Generator, seconds: float) -> IQ:
    """A remote control: pulses of 350 and 1,050 us, in telegrams of 24 bits."""
    unit_ = round(350e-6 * RATE)
    parts: list[np.ndarray] = []
    while sum(p.size for p in parts) < seconds * RATE:
        for bit in random_bits(rng, 24):
            parts += [np.ones(unit_ * (3 if bit else 1)), np.zeros(unit_ * (1 if bit else 3))]
        parts.append(np.zeros(31 * unit_))
    return np.concatenate(parts)[: round(seconds * RATE)].astype(np.complex64)


def _fast_fsk(rng: np.random.Generator, seconds: float) -> IQ:
    """Two tones as in RTTY, but with 75 random bits a second and no start and stop bits."""
    bits = np.repeat(random_bits(rng, round(seconds * 75) + 1), round(RATE / 75))
    return fm((bits[: round(seconds * RATE)] - 0.5) * 170, RATE)


KEYED = (
    Generator("keyed", RATE, 100.0, (0, 0), _keyed),
    Generator("blinking", RATE, 100.0, (0, 0), _blinking),
    Generator("remote", RATE, 4_000.0, (0, 0), _remote),
    Generator("fsk", RATE, 250.0, (0, 0), _fast_fsk),
)


@pytest.mark.parametrize("type_id", OWN)
def test_each_mode_is_measured_and_only_as_itself(type_id: str) -> None:
    observed = assert_named(type_id, Certainty.MEASURED, detectors=OWN, rate_hz=SLICE)
    assert {f.evidence.type for f in observed.findings if f.evidence} == {type_id}


def test_weak_morse_is_not_phase_keying() -> None:
    """Morse near the limit of the survey: the noise in its gaps looks like phase reversals."""
    observed, _ = one("cw", 16.0, seed=7, detectors=OWN)
    assert observed is not None
    assert {f.evidence.type for f in observed.findings if f.evidence} == {"cw"}


def test_the_speed_and_shift_are_right() -> None:
    placed = [
        Placement(generators()["cw"], CENTRE - 100_000, 25.0),
        Placement(amateur.RTTY_WIDE, CENTRE + 100_000, 20.0),
    ]
    seen = analyse(placed, CENTRE, 5.0, detectors=OWN, rate_hz=SLICE)
    facts = {f.evidence.type: f.evidence.facts for o in seen for f in o.findings if f.evidence}
    assert facts["cw"]["speed"] == pytest.approx(25, abs=1.5)
    assert facts["rtty"] == {"rate": 50.0, "shift": 450.0, "carries": "data"}


def test_pictures_on_the_lower_sideband_and_on_fm() -> None:
    placed = [
        Placement(amateur.SSTV_LOWER, CENTRE - 100_000, 20.0),
        Placement(amateur.SSTV_ON_FM, CENTRE + 100_000, 20.0),
    ]
    seen = analyse(placed, CENTRE, 4.0, detectors=("sstv",), rate_hz=SLICE)
    found = sorted(
        (str(f.evidence.facts["through"]), str(f.evidence.facts["mode"]))
        for o in seen
        for f in o.findings
        if f.evidence
    )
    assert found == [("fm", "martin-m1"), ("sideband", "scottie-s1")]


def test_text_is_dropped_unless_asked_for() -> None:
    placed = [
        Placement(generators()[t], CENTRE + 100_000 * i, 25.0)
        for i, t in enumerate(("cw", "rtty", "psk31"))
    ]
    seen = analyse(
        placed, CENTRE, 5.0, detectors=OWN, store_content_for=("cw", "rtty"), rate_hz=SLICE
    )
    for observed in seen:
        for type_id, wanted in (("cw", True), ("rtty", True), ("psk31", False)):
            found = evidence(observed, type_id)
            if found:
                assert any("TEST1" in text for text in found.content) is wanted
                assert "TEST1" not in str(dict(found.facts))


def test_noise_gives_nothing() -> None:
    assert _surest(analyse([], CENTRE, 5.0, detectors=OWN, rate_hz=SLICE)) == Certainty.UNKNOWN


def test_other_signals_are_not_amateur_modes() -> None:
    others = [g for g in generators().values() if g.type not in OWN]
    names = {"beacon-406", "inmarsat-c", "iridium", "radio-mic"}
    others = [*(g for g in others if g.type in names), *PLAIN, *KEYED]
    places = [Placement(g, CENTRE - 220_000 + 44_000 * i, 20.0) for i, g in enumerate(others)]
    seen = analyse(places, CENTRE, 6.0, detectors=OWN, rate_hz=SLICE)
    assert len(seen) >= len(places)
    assert _surest(seen) < Certainty.MEASURED
