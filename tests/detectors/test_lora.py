"""LoRa and Meshtastic: named by chirps, bandwidth, spreading factor and sync word."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.model import Certainty
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.lora import make
from airsweeper.synth.scene import Placement
from tests import harness

MINE = ["lora"]
AUDIO = 48_000
RATE = 1_200_000  # of a scene with one signal; less than usual, to save time


def _fm_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(speech(rng, round(seconds * AUDIO), AUDIO) * 2500, AUDIO)


def _am_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return (0.7 + 0.5 * speech(rng, round(seconds * AUDIO), AUDIO)).astype(np.complex64)


def _carrier(_: np.random.Generator, seconds: float) -> IQ:
    return np.ones(round(seconds * AUDIO), np.complex64)


def _noise(rng: np.random.Generator, seconds: float) -> IQ:
    pairs = rng.standard_normal((round(seconds * 150_000), 2), np.float32)
    return unit(pairs.view(np.complex64)[:, 0])


PLAIN = (
    Generator("fm-voice", AUDIO, 9_000, (0, 0), _fm_voice),
    Generator("am-voice", AUDIO, 6_000, (0, 0), _am_voice),
    Generator("bare-carrier", AUDIO, 1_000, (0, 0), _carrier),
    Generator("noise", 150_000, 150_000, (0, 0), _noise),
)


@pytest.mark.parametrize(
    ("type_id", "bandwidth", "factors"),
    [("lora", 125_000, range(7, 11)), ("meshtastic", 250_000, [11])],
)
def test_named_by_its_chirps(type_id: str, bandwidth: int, factors: list[int]) -> None:
    seen = harness.assert_named(type_id, Certainty.MEASURED, detectors=MINE, rate_hz=RATE)
    found = harness.evidence(seen, type_id)
    assert found is not None
    assert found.type == type_id
    assert found.facts["bandwidth"] == bandwidth
    assert found.facts["factor"] in factors


@pytest.mark.parametrize("inverted", [False, True])
@pytest.mark.parametrize(("bandwidth", "factor"), [(62_500, 9), (500_000, 8), (125_000, 12)])
def test_bandwidth_and_factor_are_right(bandwidth: int, factor: int, inverted: bool) -> None:
    band = (868_100_000, 868_100_000)
    wave = make("lora", bandwidth, (factor,), 0x12, 8, band, inverted)
    seconds = 3.0 if factor == 12 else 1.0
    seen = harness.analyse(
        [Placement(wave, 868_100_000, 20.0)], 868_300_000, seconds, rate_hz=RATE, detectors=MINE
    )
    facts = [f.evidence.facts for o in seen for f in o.findings if f.evidence]
    assert [(f["bandwidth"], f["factor"]) for f in facts] == [(bandwidth, factor)]


def test_the_private_sync_word_is_not_meshtastic() -> None:
    """The same modem settings as Meshtastic, with the sync word of any other private network."""
    wave = make("lora", 250_000, (11,), 0x12, 16, (0, 0))
    seen = harness.analyse(
        [Placement(wave, 869_500_000, 20.0)], 869_700_000, 2.0, rate_hz=RATE, detectors=MINE
    )
    assert {f.evidence.type for o in seen for f in o.findings if f.evidence} == {"lora"}


def test_nothing_on_other_signals() -> None:
    known = generators()
    others = [known[name] for name in ("wmbus", "zwave", "sigfox", "ook-device", "fsk-device")]
    others += [known["data"], known["sensor-tyre"], known["sensor-remote"], *PLAIN]
    placed = [Placement(wave, 432_100_000 + 220_000 * n, 22.0) for n, wave in enumerate(others[:9])]
    seen = harness.analyse(placed, 433_000_000, 1.5, detectors=MINE)
    placed = [Placement(wave, 432_300_000 + 300_000 * n, 22.0) for n, wave in enumerate(others[9:])]
    seen += harness.analyse(placed, 433_000_000, 1.5, detectors=MINE)
    assert len(seen) >= len(others)
    assert not [f for o in seen for f in o.findings]


def test_nothing_on_noise() -> None:
    seen = harness.analyse([], 868_000_000, 2.0, detectors=MINE)
    assert not [f for o in seen for f in o.findings]
