"""Digital selective calling, on generated signals only."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.detectors.dsc import DETECTORS, listen, symbols
from airsweeper.model import Certainty
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.dsc import sequence, symbol
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence

NAMES = [detector.name for detector in DETECTORS]
CENTRE = 156_000_000
SLOW = 250_000  # a call at 100 baud lasts 8 seconds, so its scenes use a narrow recording


def fm_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(speech(rng, round(seconds * 48_000), 48_000) * 2500, 48_000)


def am_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return unit(1 + 0.8 * speech(rng, round(seconds * 48_000), 48_000) + 0j)


def carrier(rng: np.random.Generator, seconds: float) -> IQ:
    return np.ones(round(seconds * 48_000), np.complex64)


OTHERS = [
    Generator("fm-voice", 48_000, 9_000, (0, 0), fm_voice),
    Generator("am-voice", 48_000, 6_000, (0, 0), am_voice),
    Generator("carrier", 48_000, 1_000, (0, 0), carrier),
]


@pytest.mark.parametrize(("type_id", "rate"), [("dsc-vhf", 2_400_000), ("dsc-mf", SLOW)])
@pytest.mark.parametrize("snr_db", [20.0, 12.0])
def test_named(type_id: str, rate: int, snr_db: float) -> None:
    observed = assert_named(
        type_id, Certainty.DECODED, snr_db=snr_db, detectors=NAMES, rate_hz=rate
    )
    found = evidence(observed, type_id)
    assert found is not None
    assert found.content == ()
    for marker in generators()[type_id].markers:
        assert marker not in str(dict(found.facts))


def test_text_goes_to_content() -> None:
    placed = [Placement(generators()["dsc-vhf"], CENTRE + 525_000, 20.0)]
    everything = analyse(placed, CENTRE, 1.5, detectors=NAMES, store_content_for=("dsc-vhf",))
    text = [
        line for o in everything for f in o.findings if f.evidence for line in f.evidence.content
    ]
    assert any("99900000" in line for line in text)


def test_nothing_on_other_signals() -> None:
    packet = ("ais", "ax25-1200", "aprs", "ax25-9600")
    sondes = ("rs41", "dfm", "m10", "m20", "imet", "lms6", "meisei")
    signals = [*OTHERS, *(generators()[type_id] for type_id in (*packet, *sondes))]
    placed = [
        Placement(signal, CENTRE - 850_000 + 130_000 * place, 20.0)
        for place, signal in enumerate(signals)
    ]
    everything = analyse(placed, CENTRE, 3.0, detectors=NAMES)
    assert len(everything) >= len(signals)
    assert [f for o in everything for f in o.findings] == []


def test_nothing_on_noise() -> None:
    everything = analyse([], CENTRE, 2.0, detectors=NAMES)
    assert [f for o in everything for f in o.findings] == []


def test_symbols_of_the_standard() -> None:
    """Rows of table A1-1 of the recommendation, Y as a one."""
    rows = {0: "BBBBBBBYYY", 104: "BBBYBYYYBB", 112: "BBBBYYYYBB", 127: "YYYYYYYBBB"}
    for value, row in rows.items():
        assert symbol(value) == [int(letter == "Y") for letter in row]


def test_one_wrong_symbol_is_repaired_and_a_wrong_check_is_not() -> None:
    bits = np.array(sequence(np.random.default_rng(1), 20), np.uint8)
    bits = np.concatenate([bits, np.zeros(400, np.uint8)])
    assert len(listen([bits])[1]) == 1
    start = 20 + 120 + 20 * 8  # the first copy of a symbol in the middle of the call
    once = bits.copy()
    once[start] ^= 1
    assert len(listen([once])[1]) == 1
    twice = once.copy()
    twice[start + 50] ^= 1
    assert listen([twice])[1] == []


def test_random_bits_make_no_call() -> None:
    bits = np.random.default_rng(1).integers(0, 2, 2_000_000, dtype=np.uint8)
    share = float(np.mean(symbols(bits) >= 0))
    assert share == pytest.approx(1 / 8, rel=0.02)
    best, calls = listen([bits])
    assert calls == []
    assert best < 6
