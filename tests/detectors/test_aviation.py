"""ACARS, VDL Mode 2, VOR, ILS, DME and UAT, on generated signals only."""

from __future__ import annotations

from dataclasses import replace
from functools import partial

import numpy as np
import pytest

from airsweeper.catalogue import Observed
from airsweeper.detectors.aviation import DETECTORS, ident_length, rs_correct
from airsweeper.model import Certainty
from airsweeper.synth import aviation, generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence

NAMES = [d.name for d in DETECTORS]
RATE = 24_000


def _am(rng: np.random.Generator, seconds: float) -> IQ:
    return unit(1 + 0.85 * speech(rng, round(seconds * RATE), RATE) + 0j)


def _fm(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(2500 * speech(rng, round(seconds * RATE), RATE), RATE)


def _carrier(rng: np.random.Generator, seconds: float) -> IQ:
    return np.ones(round(seconds * RATE), np.complex64)


AM = Generator("am-voice", RATE, 6_000, (0, 0), _am)
FM = Generator("nfm-voice", RATE, 11_000, (0, 0), _fm)
CARRIER = Generator("carrier", RATE, 1_000, (0, 0), _carrier)


def _claims(observed: tuple[Observed, ...]) -> list[tuple[int, str]]:
    return [
        (o.candidate.centre_hz, f.evidence.type)
        for o in observed
        for f in o.findings
        if f.evidence and f.evidence.certainty >= Certainty.LIKELY
    ]


def _errors(observed: tuple[Observed, ...]) -> list[str | None]:
    return [f.error for o in observed for f in o.findings if f.error]


@pytest.mark.parametrize(
    ("type_id", "certainty"),
    [
        ("acars", Certainty.DECODED),
        ("vdl2", Certainty.DECODED),
        ("vor", Certainty.MEASURED),
        ("ils", Certainty.MEASURED),
        ("dme", Certainty.MEASURED),
        ("uat", Certainty.DECODED),
    ],
)
def test_named(type_id: str, certainty: Certainty) -> None:
    observed = assert_named(type_id, certainty, detectors=NAMES)
    assert observed.named.type == type_id
    assert not observed.named.disputed
    assert {name for _, name in _claims((observed,))} == {type_id}


@pytest.mark.parametrize("type_id", ["acars", "vdl2", "vor", "ils", "dme", "uat"])
def test_named_when_weak(type_id: str) -> None:
    assert_named(type_id, Certainty.MEASURED, snr_db=12, seed=4, detectors=NAMES)


def test_neighbours_keep_their_own_names() -> None:
    """All the narrow types and plain voice side by side, where VOR and ILS may be reported."""
    made = generators()
    centre = 110_000_000
    placed = {
        109_200_000: made["acars"],
        109_400_000: made["vdl2"],
        109_600_000: made["vor"],
        109_900_000: made["ils"],
        110_150_000: AM,
        110_350_000: FM,
        110_550_000: CARRIER,
    }
    scene = [Placement(g, hz, 20.0) for hz, g in placed.items()]
    observed = analyse(scene, centre, 2.0, seed=2, detectors=NAMES)
    assert not _errors(observed)
    claimed = set()
    for hz, name in _claims(observed):
        nearest = min(placed, key=lambda p: abs(p - hz))
        assert placed[nearest].type == name
        claimed.add(name)
    assert claimed == {"acars", "vdl2", "vor", "ils"}


@pytest.mark.parametrize("centre", [110_000_000, 978_300_000])
def test_noise_is_nothing(centre: int) -> None:
    observed = analyse([], centre, 2.0, seed=5, detectors=NAMES)
    assert not _claims(observed)
    assert not _errors(observed)


@pytest.mark.parametrize("generator", [AM, FM, CARRIER, generators()["mode-s"]])
def test_other_signals_are_not_pulses_or_messages(generator: Generator) -> None:
    placed = [Placement(generator, 978_000_000, 25.0)]
    observed = analyse(placed, 978_000_000, 1.0, seed=6, detectors=NAMES)
    assert not _claims(observed)
    assert not _errors(observed)


@pytest.mark.parametrize("difference", [0.0, 0.5])
def test_glide_path_is_told_from_localiser(difference: float) -> None:
    make = partial(aviation.ils_tones, depth=0.4, difference=difference, ident=0.0)
    path = replace(generators()["ils"], make=make, markers=())
    observed = analyse([Placement(path, 332_000_000, 20.0)], 332_300_000, 2.0, detectors=NAMES)
    found = [evidence(o, "ils") for o in observed]
    roles = [e.facts["role"] for e in found if e]
    assert roles == ["glide-path"]


def test_acars_text_only_when_asked_for() -> None:
    markers = generators()["acars"].markers
    placed = [Placement(generators()["acars"], 131_000_000, 20.0)]
    run = partial(analyse, placed, 131_300_000, 2.0, detectors=["acars"])
    for observed in run():
        item = evidence(observed, "acars")
        assert item is None or not item.content
        assert not any(marker in repr(observed) for marker in markers)
    kept = [evidence(o, "acars") for o in run(store_content_for=("acars",))]
    assert any(aviation.TEXT in text for e in kept if e for text in e.content)


def test_code_words_match_the_uat_manual() -> None:
    """The worked example in appendix G.2 of the ICAO implementation manual, with its address."""
    data = bytes.fromhex("00faa123555555c0000003540644" + "32c02800")
    parity = bytes.fromhex("fe97c434e1ff5365cf8fafe4")
    assert aviation.rs_parity(data, 12) == parity
    word = bytearray(data + parity)
    for place in (0, 5, 11, 17, 20, 29):
        word[place] ^= 0x5A
    assert rs_correct(bytes(word), 12) == data + parity
    word[7] ^= 1
    assert rs_correct(bytes(word), 12) is None


@pytest.mark.parametrize("key", ["vor", "ils"])
def test_repeated_identification(key: str) -> None:
    found = assert_named(key, Certainty.MEASURED, seconds=16, detectors=[key], rate_hz=600_000)
    hit = evidence(found, key)
    assert hit and hit.certainty == Certainty.MEASURED
    assert hit.facts.get("ident_letters") == 3
    assert hit.content == ()
    assert aviation.IDENT not in str(hit.facts)


def test_identification_controls() -> None:
    rng = np.random.default_rng(2)
    rate = aviation.NAV_RATE
    iq = aviation.ils(rng, 16)
    assert ident_length(abs(iq), rate) == 3
    assert ident_length(abs(iq[: rate * 6]), rate) is None
    assert ident_length(abs(aviation.ils_tones(rng, 16, 0.2, 0.1, 0)), rate) is None
    assert ident_length(abs(aviation.ils_tones(rng, 16, 0.2, 0.1, 0.1, 1070)), rate) is None
    assert ident_length(rng.permutation(abs(iq)), rate) is None
    assert ident_length(abs(rng.normal(size=len(iq))), rate) is None


def test_offset_localiser_identification() -> None:
    from scipy import signal as dsp

    from airsweeper.channel import Channel
    from airsweeper.detectors.aviation import Ils
    from airsweeper.detectors.base import Context
    from airsweeper.model import Candidate, Span

    rate = aviation.NAV_RATE
    rng = np.random.default_rng(83)
    x = aviation.ils(rng, 20)
    t = np.arange(len(x)) / rate
    # Two adjacent carriers with different field strengths hide the AM
    # in the envelope of the whole cut.
    other = (1 + 0.12 * np.sin(2 * np.pi * 30 * t)) * np.exp(2j * np.pi * 4300 * t)
    centre = 109_900_000
    spans = (Span(0, 20),)
    candidate = Candidate(0, centre - 6000, centre + 6000, centre, 20, -30, 1, spans)

    def found(signal: IQ, offset: int) -> bool:
        y = (signal * np.exp(2j * np.pi * offset * t) + 0.92 * other).astype("c8")
        y = dsp.fftconvolve(y, dsp.firwin(201, 6000, fs=rate).astype("f4"), mode="same")
        channel = Channel(candidate, rate, y, spans, 0.01)
        return any(
            e.facts.get("ident_letters") == 3
            for e in Ils().examine(channel, Context(centre, rate, 20))
        )

    assert found(x, -4200)
    assert not found(x, -11000)
    assert not found(aviation.ils_tones(rng, 20, 0.2, 0.03, 0), -4200)
    assert not found(aviation.vor(rng, 20), -4200)


def test_pretuned_vor_identification() -> None:
    from scipy import signal

    from airsweeper.detectors.aviation import Vor

    rng = np.random.default_rng(6)
    vor = Vor()
    wave = signal.resample_poly(aviation.vor(rng, 20), 25, 24)
    assert vor.channel_ident_length(wave, 50000) == 3
    assert vor.channel_ident_length(wave[:500000], 50000) is None
    assert vor.channel_ident_length(aviation.ils(rng, 20), aviation.NAV_RATE) is None


@pytest.mark.parametrize(
    ("identifier", "expected"), [("ET", 2), ("TE", 2), ("T", None), ("S", None)]
)
def test_two_single_mark_letters(identifier: str, expected: int | None) -> None:
    rng = np.random.default_rng(20)
    wave = aviation.ils_tones(rng, 24, 0.2, 0.03, 0.1, identifier=identifier)
    assert ident_length(abs(wave), aviation.NAV_RATE) == expected
