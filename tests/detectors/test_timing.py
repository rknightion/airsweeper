"""Hoppers and repeating bursts are found and measured, and scattered bursts are not taken for either."""

from __future__ import annotations

from functools import partial

import numpy as np
import pytest

from airsweeper.model import Certainty
from airsweeper.synth.base import IQ, Generator
from airsweeper.synth.scene import Placement, mix
from airsweeper.synth.timing import burst, hopper, repeater
from airsweeper.trial import search
from tests.harness import analyse, assert_named

CENTRE = 868_000_000
BURST = Generator("burst", 96_000, 25_000, (0, 0), burst)
CHANNELS = [CENTRE + n * 50_000 for n in range(-18, 19)]


def _names(placed: list[Placement], seed: int, seconds: float = 10.0) -> list[str | None]:
    found = analyse(placed, CENTRE, seconds, seed, detectors=["timing"])
    return [o.named.type for o in found]


@pytest.mark.parametrize("type_id", ["hopping", "repeating"])
def test_named(type_id: str) -> None:
    assert_named(type_id, Certainty.MEASURED, seed=3, detectors=["timing"])


def _hops(rng: np.random.Generator, seconds: float, order: list[int]) -> IQ:
    """The generator's hopper, with its own random order written down."""
    state = rng.bit_generator.state
    order[:] = rng.permutation(24).tolist()
    rng.bit_generator.state = state
    return hopper(rng, seconds, levels_db=(-24.0, 0.0))


def test_a_hopper_with_weak_channels_is_measured_whole() -> None:
    # the weakest channels are at -4 dB, where the search finds no single burst
    order: list[int] = []
    made = Generator("hopper", 2_000_000, 25_000, (0, 0), partial(_hops, order=order))
    found = analyse([Placement(made, CENTRE, 20.0)], CENTRE, 10.0, 1, detectors=["timing"])
    (whole,) = [o for o in found if o.named.type == "hopping"]
    evidence = whole.findings[0].evidence
    assert evidence is not None
    facts = evidence.facts
    assert facts["cycle"] == pytest.approx(0.96, abs=0.001)
    assert facts["hop"] == pytest.approx(0.04, abs=0.0001)
    assert facts["spacing"] == pytest.approx(50_000, rel=0.01)
    assert (facts["slots"], facts["channels"]) == (24, 24)
    # which slot comes first depends only on when the recording began
    heard = [int(n) for n in str(facts["order"]).split()]
    turn = heard.index(order[0])
    assert heard[turn:] + heard[:turn] == order
    assert whole.candidate.low_hz < CENTRE - 575_000
    assert whole.candidate.high_hz > CENTRE + 575_000
    assert whole.candidate.origin == "fold"


def test_short_bursts_in_long_slots_do_not_shorten_the_slot() -> None:
    made = Generator("hopper", 2_000_000, 25_000, (0, 0), partial(hopper, share=0.4))
    found = analyse([Placement(made, CENTRE, 20.0)], CENTRE, 10.0, 1, detectors=["timing"])
    (whole,) = [o for o in found if o.named.type == "hopping"]
    evidence = whole.findings[0].evidence
    assert evidence is not None
    assert evidence.facts["hop"] == pytest.approx(0.04, abs=0.0001)
    assert evidence.facts["slots"] == 24
    assert "-" not in str(evidence.facts["order"]).split()


def test_a_hopper_with_no_cycle_in_the_recording_is_still_one_signal() -> None:
    rng = np.random.default_rng(1)
    placed = [
        Placement(BURST, int(rng.choice(CHANNELS)), 15.0, 0.1 + 0.025 * n, 0.02) for n in range(380)
    ]
    found = analyse(placed, CENTRE, 10.0, 1, detectors=["timing"])
    (whole,) = [o for o in found if o.named.type == "hopping"]
    evidence = whole.findings[0].evidence
    assert evidence is not None
    assert evidence.facts["hop"] == pytest.approx(0.025, abs=0.0001)
    assert "cycle" not in evidence.facts
    assert len(found) <= 2


def test_repeats_are_found_far_below_the_level_of_one_burst() -> None:
    device = Generator("device", 96_000, 25_000, (0, 0), partial(repeater, interval_s=0.7))
    alone = together = 0
    for seed in range(4):
        placed = [Placement(device, CENTRE + 300_000, -6.0)]
        iq = mix(placed, CENTRE, 2_400_000, 10.0, np.random.default_rng(seed))
        alone += any(
            abs(c.centre_hz - placed[0].centre_hz) < 20_000 for c in search(iq, CENTRE, 2_400_000)
        )
        for o in analyse(placed, CENTRE, 10.0, seed, detectors=["timing"]):
            evidence = o.findings[0].evidence if o.findings else None
            if evidence and abs(o.candidate.centre_hz - placed[0].centre_hz) < 20_000:
                assert evidence.facts["interval"] == pytest.approx(0.7, abs=0.003)
                together += 1
    assert alone == 0
    assert together >= 3


def _scattered(rng: np.random.Generator) -> list[Placement]:
    """Devices that send alike bursts at random times on 12 channels."""
    places = rng.choice(CHANNELS, 12, replace=False)
    return [
        Placement(BURST, int(rng.choice(places)), rng.uniform(5, 25), rng.uniform(0, 9.9), 0.03)
        for _ in range(200)
    ]


def _bunched(rng: np.random.Generator) -> list[Placement]:
    """Messages at random times, each sent five times in a row."""
    out = []
    for _ in range(12):
        hz, at = int(rng.choice(CHANNELS)), rng.uniform(0, 9.4)
        out += [Placement(BURST, hz, 20.0, at + 0.08 * n, 0.03) for n in range(5)]
    return out


def _one_model(rng: np.random.Generator) -> list[Placement]:
    """Eight devices of one model: one interval, but each on its own channel and at its own time."""
    interval, out = rng.uniform(0.6, 1.2), []
    for hz in rng.choice(CHANNELS, 8, replace=False):
        times = np.arange(rng.uniform(0, interval), 9.9, interval)
        out += [Placement(BURST, int(hz), 12.0, float(t), 0.03) for t in times]
    return out


def test_devices_with_one_interval_are_not_one_hopper() -> None:
    for seed in range(3):
        names = _names(_one_model(np.random.default_rng(seed)), seed)
        assert names.count("repeating") >= 5
        assert "hopping" not in names


def test_a_hopper_is_measured_where_no_burst_can_be_seen() -> None:
    hops = Generator("hopper", 2_000_000, 25_000, (0, 0), hopper)
    placed = [Placement(hops, CENTRE, -6.0)]
    iq = mix(placed, CENTRE, 2_400_000, 10.0, np.random.default_rng(2))
    assert not search(iq, CENTRE, 2_400_000)
    (whole,) = analyse(placed, CENTRE, 10.0, 2, detectors=["timing"])
    evidence = whole.findings[0].evidence
    assert evidence is not None
    assert evidence.facts["cycle"] == pytest.approx(0.96, abs=0.002)
    assert (evidence.facts["slots"], evidence.facts["channels"]) == (24, 24)


def test_nothing_regular_gives_no_clock() -> None:
    for seed in range(4):
        rng = np.random.default_rng(seed)
        assert _names([], seed) == []
        assert set(_names(_scattered(rng), seed)) <= {None}
        assert set(_names(_bunched(rng), seed)) <= {None}


def test_a_known_type_is_a_better_name_than_its_timing() -> None:
    # the plain FSK detector says only "likely", and the interval is certain
    device = Generator("device", 96_000, 25_000, (0, 0), partial(repeater, interval_s=0.7))
    found = analyse([Placement(device, CENTRE + 300_000, 20.0)], CENTRE, 10.0, 1)
    (one,) = found
    assert one.named.type == "fsk-device"
    assert not one.named.disputed
    assert any(f.evidence and f.evidence.type == "repeating" for f in one.findings)
