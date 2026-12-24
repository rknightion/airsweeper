"""Voice is named, its access tones are read, and data is not taken for speech."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.model import Certainty
from airsweeper.synth.analogue import dcs_bits, nfm
from airsweeper.synth.base import (
    Generator,
    dibits_to_levels,
    fm,
    fsk4,
    gfsk,
    random_bits,
    unit,
)
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence, one

OWN = ["nfm-voice", "am-voice", "ssb-voice"]


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize(
    ("type_id", "level"),
    [
        ("nfm-voice", Certainty.MEASURED),
        ("am-voice", Certainty.MEASURED),
        ("ssb-voice", Certainty.LIKELY),
    ],
)
def test_named(type_id: str, level: Certainty, seed: int) -> None:
    assert_named(type_id, level, seed=seed, detectors=OWN)


@pytest.mark.parametrize("access", ["ctcss", "dcs"])
def test_access_tones(access: str) -> None:
    voice = Generator("v", 48_000, 9000, (0, 0), lambda rng, s: nfm(rng, s, access))
    found = analyse([Placement(voice, 446_050_000, 20.0)], 446_000_000, 3.0, detectors=OWN)
    facts = [e.facts for o in found if (e := evidence(o, "nfm-voice"))]
    assert ("tone" if access == "ctcss" else "code") in facts[0]


def test_code_words_are_the_published_ones() -> None:
    # code 023 is sent as the 23-bit word 0x763813, least significant bit first (TIA-603)
    assert sum(bit << i for i, bit in enumerate(dcs_bits("023"))) == 0x763813


def _data(kind: str) -> Generator:
    def make(rng: np.random.Generator, seconds: float) -> np.ndarray:
        count = round(seconds * 4800)
        if kind == "4fsk":
            return fsk4(dibits_to_levels(random_bits(rng, 2 * count)), 10, 48_000, 648, 0.2)
        if kind == "gfsk":
            return gfsk(random_bits(rng, 2 * count), 5, 48_000, 2400, 0.4)
        tones = np.repeat(np.where(random_bits(rng, count // 4), 1200, 2200), 40)
        audio = np.sin(2 * np.pi * np.cumsum(tones) / 48_000)
        if kind == "am-data":
            return unit((1 + 0.6 * audio).astype(np.complex64))
        return fm(3000 * audio, 48_000)

    return Generator(kind, 48_000, 9000, (0, 0), make)


@pytest.mark.parametrize("kind", ["4fsk", "gfsk", "am-data", "fm-data"])
def test_data_is_not_speech(kind: str) -> None:
    for seed in (1, 2):
        found = analyse(
            [Placement(_data(kind), 446_050_000, 20.0)], 446_000_000, 3.0, seed, detectors=OWN
        )
        assert found
        assert {o.named.type for o in found} == {None}


def test_a_bare_carrier_is_not_speech() -> None:
    observed, _ = one("carrier", detectors=OWN)
    assert observed is not None
    assert observed.named.type is None


@pytest.mark.parametrize(("seed", "centre"), [(0, 127_000_000), (9, 162_000_000)])
def test_pulsed_comb_edges_are_not_speech(seed: int, centre: int) -> None:
    from airsweeper.bench import _scene

    found = analyse(_scene("comb-pulsed", seed), centre, 3.0, seed, detectors=[*OWN, "pulsed-comb"])
    assert any(o.named.type == "comb-pulsed" for o in found)
    assert not [o.named.type for o in found if o.named.type in OWN]
