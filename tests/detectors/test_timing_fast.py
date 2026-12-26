"""Short hopping cycles are measured whole without naming fast single-channel bursts."""

from __future__ import annotations

from functools import partial

import pytest

from airsweeper.synth.base import Generator
from airsweeper.synth.scene import Placement
from airsweeper.synth.timing import hopper, repeater
from tests.harness import analyse, evidence

CENTRE = 868_000_000
HOPPER = Generator("hopper", 2_000_000, 25_000, (0, 0), partial(hopper, slots=7, slot_s=0.02))


def _one_short_hopper(snr_db: float, seed: int) -> bool:
    found = analyse([Placement(HOPPER, CENTRE, snr_db)], CENTRE, 10.0, seed, detectors=["timing"])
    if len(found) != 1 or found[0].named.type != "hopping":
        return False
    measured = evidence(found[0], "hopping")
    assert measured is not None
    return measured.facts["cycle"] == pytest.approx(0.14, abs=0.001) and (
        measured.facts["slots"],
        measured.facts["channels"],
    ) == (7, 7)


def test_weak_fast_hopper_is_one_signal() -> None:
    seeds = [seed for seed in range(10) if _one_short_hopper(0.0, seed)]
    assert len(seeds) >= 9, f"one 0.14 s hopper in only {len(seeds)} of 10 seeds: {seeds}"


@pytest.mark.parametrize(("snr_db", "seed"), [(3.0, 0), (10.0, 5)])
def test_stronger_fast_hopper_reports_the_shortest_cycle(snr_db: float, seed: int) -> None:
    assert _one_short_hopper(snr_db, seed)


def test_fast_single_channel_bursts_do_not_get_a_timing_name() -> None:
    device = Generator(
        "device", 96_000, 25_000, (0, 0), partial(repeater, interval_s=0.14, burst_s=0.017)
    )
    found = analyse(
        [Placement(device, CENTRE + 300_000, 10.0)], CENTRE, 10.0, 1, detectors=["timing"]
    )
    assert found
    assert all(o.named.type is None for o in found)
