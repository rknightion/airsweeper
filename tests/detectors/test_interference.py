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
