"""Wrong names and lost signals that the benchmark once showed."""

from __future__ import annotations

import pytest

from airsweeper.synth import generators
from airsweeper.synth.scene import Placement
from airsweeper.trial import analyse, one


def test_the_beat_of_two_carriers_is_no_data() -> None:
    carrier = generators()["carrier"]
    placed = [Placement(carrier, 433_500_000, 25.0), Placement(carrier, 433_503_000, 22.0)]
    names = {o.named.type for o in analyse(placed, 433_800_000, 3.0)}
    assert not names & {"data", "fsk-device", "ook-device"}


@pytest.mark.parametrize("seed", [30_002, 30_006])
def test_a_strong_pager_is_one_signal(seed: int) -> None:
    near, _ = one("flex", 30.0, seed=seed)
    assert near
    assert near.named.type == "flex"


@pytest.mark.parametrize("seed", [20_001, 20_004, 20_006])
def test_a_radar_is_no_television(seed: int) -> None:
    near, everything = one("radar-l", 20.0, seed=seed)
    assert near
    assert near.named.type == "radar-l"
    assert not {o.named.type for o in everything} & {"dvb-t", "dvb-t2", "ofdm"}


def test_the_clicks_of_strong_morse_do_not_hide_it() -> None:
    near, _ = one("cw", 30.0, seed=30_001)
    assert near
    assert near.named.type == "cw"
