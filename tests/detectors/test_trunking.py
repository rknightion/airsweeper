"""Trunked radio control channels, all from generated signals."""

from __future__ import annotations

import pytest

from airsweeper.model import Certainty
from airsweeper.synth import generators
from airsweeper.synth.base import Generator
from airsweeper.synth.scene import Placement
from airsweeper.synth.trunking import mpt_system_word
from tests.detectors.test_fourfsk import CENTRE, make_am_voice, make_carrier, make_fm_voice
from tests.harness import analyse, assert_named, evidence

TYPES = ["dmr-tier3", "p25-control", "mpt1327", "edacs", "smartnet"]


@pytest.mark.parametrize("name", TYPES)
def test_decoded(name: str) -> None:
    observed = assert_named(name, Certainty.DECODED, detectors=["trunking"])
    found = evidence(observed, name)
    assert found is not None
    assert found.facts["carries"] == "control"


@pytest.mark.parametrize("name", ["dmr-tier3", "p25-control"])
def test_control_channel_wins_over_voice(name: str) -> None:
    """The voice detector knows these signals too, and must leave them alone."""
    observed = assert_named(name, Certainty.DECODED, detectors=["trunking", "fourfsk"])
    assert not observed.named.disputed


def test_silent_on_everything_else() -> None:
    others = [generators()[name] for name in ("dmr", "dpmr", "nxdn", "p25-1", "p25-2")]
    others += [generators()[name] for name in ("ysf", "dstar", "m17")]
    for make, width in ((make_fm_voice, 9000), (make_am_voice, 6000), (make_carrier, 3000)):
        others.append(Generator("mpt1327", 48_000, width, (CENTRE, CENTRE), make))
    placed = [
        Placement(maker, CENTRE - 500_000 + 100_000 * index, 20)
        for index, maker in enumerate(others)
    ]
    seen = analyse(placed, CENTRE + 20_000, 2.0, detectors=["trunking"])
    assert len(seen) >= len(others)
    for observed in seen:
        assert not [f for f in observed.findings if f.evidence or f.error]


def test_silent_on_noise() -> None:
    assert not [o for o in analyse([], CENTRE, 2.0, detectors=["trunking"]) if o.named.type]


@pytest.mark.parametrize("system", [0, 1, 0x1ABC, 0x7FFF])
def test_mpt1327_system_word(system: int) -> None:
    """Its last 32 bits must come out as the preamble and the sync word, whatever the system."""
    word = mpt_system_word(system)
    assert word & 0xFFFFFFFF == 0xAAAAC4D7
    assert word >> 48 == system
