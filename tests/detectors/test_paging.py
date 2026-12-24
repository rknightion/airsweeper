"""POCSAG, FLEX and ERMES, on generated signals."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from airsweeper.channel import Channel
from airsweeper.detectors import paging as module
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Span
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named

DETECTORS = ["pocsag", "flex", "ermes"]
OTHERS = ["tetra-down", "tetra-up", "dtmf", "zvei", "ccir", "eea"]
AIMS = {
    "pocsag": Certainty.DECODED,
    "flex": Certainty.DECODED,
    "ermes": Certainty.MEASURED,
}


@pytest.mark.parametrize("type_id", AIMS)
@pytest.mark.parametrize("snr_db", [20.0, 10.0])
def test_named_at_its_aim(type_id: str, snr_db: float) -> None:
    seen = assert_named(type_id, AIMS[type_id], snr_db, detectors=DETECTORS)
    assert {f.evidence.type for f in seen.findings if f.evidence} == {type_id}
    assert not any(f.evidence.content for f in seen.findings if f.evidence)


def _inverted(type_id: str) -> Generator:
    plain = generators()[type_id]
    return replace(plain, make=lambda rng, seconds: np.conj(plain.make(rng, seconds)))


def test_either_polarity() -> None:
    placed = [
        Placement(_inverted(type_id), 433_100_000 + 100_000 * n, 20.0)
        for n, type_id in enumerate(AIMS)
    ]
    seen = analyse(placed, 433_000_000, 3.0, detectors=DETECTORS)
    named = {o.named.type: o.named.certainty for o in seen}
    assert named == AIMS


def test_text_is_read_when_wanted() -> None:
    placed = [Placement(generators()["pocsag"], 433_100_000, 20.0)]
    seen = analyse(placed, 433_000_000, 6.0, detectors=DETECTORS, store_content_for=("pocsag",))
    (found,) = [f.evidence for o in seen for f in o.findings if f.evidence]
    text = " ".join(found.content)
    assert "TEST1 CALL 5550142" in text
    assert "5550143" in text


def _fm(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(speech(rng, round(seconds * 48_000), 48_000) * 2500, 48_000)


def _am(rng: np.random.Generator, seconds: float) -> IQ:
    audio = speech(rng, round(seconds * 48_000), 48_000)
    return unit((1 + 0.8 * audio).astype(np.complex64))


def _carrier(rng: np.random.Generator, seconds: float) -> IQ:
    return np.ones(round(seconds * 48_000), np.complex64)


PLAIN = [
    Generator("fm", 48_000, 7_000, (0, 0), _fm),
    Generator("am", 48_000, 6_000, (0, 0), _am),
    Generator("carrier", 48_000, 1_000, (0, 0), _carrier),
]


def test_nothing_on_other_signals() -> None:
    others = [generators()[name] for name in OTHERS] + PLAIN
    placed = [
        Placement(generator, 433_000_000 + 100_000 * (n - len(others) // 2) + 20_000, 20.0)
        for n, generator in enumerate(others)
    ]
    seen = analyse(placed, 433_000_000, 2.0, detectors=DETECTORS)
    assert len(seen) >= len(others)
    assert not [f for o in seen for f in o.findings]


def test_nothing_on_noise() -> None:
    """Noise makes no candidates, so give the detectors a channel of it directly."""
    rng = np.random.default_rng(3)
    for rate, width in ((25_000, 12_000), (50_000, 22_000)):
        whole = (Span(0.0, 20.0),)
        iq = rng.standard_normal((20 * rate, 2), np.float32).view(np.complex64)[:, 0]
        candidate = Candidate(0, 0, width, width // 2, 5.0, -60.0, 1.0, whole)
        for detector in module.DETECTORS:
            channel = Channel(candidate, rate, iq, whole, 2.0)
            assert not list(detector.examine(channel, Context(0, 2_400_000, 20.0)))


@pytest.mark.parametrize("pager", ["pocsag", "flex"])
@pytest.mark.parametrize("duration", [0.020, 0.025])
def test_a_train_of_short_hops_cannot_take_a_pager_name(pager: str, duration: float) -> None:
    from airsweeper.model import Measurements
    from airsweeper.naming import from_findings
    from airsweeper.packs import Band, BandPlan
    from airsweeper.taxonomy import load

    plan = BandPlan("test", (Band(100_000_000, 101_000_000, "test", (pager,), 12500),))
    spans = tuple(Span(i / 10, i / 10 + duration) for i in range(20))
    burst = Candidate(0, 100_494_000, 100_506_000, 100_500_000, 20, -30, 0.25, spans)
    shape = Measurements(
        12000, duration, 0.1, 0.1, 0, 4500, 2, None, 0, frozenset({"constant_envelope"})
    )
    result = from_findings(burst, shape, (), plan, load())
    assert result.type is None and result.hint is None
    long = replace(burst, spans=(Span(0, 1),))
    assert from_findings(long, replace(shape, burst_s=1), (), plan, load()).type == pager


@pytest.mark.parametrize(("name", "other"), [("flex", "pocsag"), ("pocsag", "flex")])
def test_checked_words_with_tuning_error(name: str, other: str) -> None:
    from airsweeper.synth.scene import mix

    detector = next(d for d in module.DETECTORS if d.name == name)
    spans = (Span(0, 4),)
    candidate = Candidate(0, -7500, 7500, 0, 20, -30, 1, spans)
    for kind in (name, other):
        placed = [Placement(generators()[kind], -850, 20)]
        iq = mix(placed, 0, 48_000, 4, np.random.default_rng(42))
        channel = Channel(candidate, 48_000, iq, spans, 0.0001)
        hits = list(detector.examine(channel, Context(0, 48_000, 4)))
        if kind == other:
            assert not hits
        else:
            (hit,) = hits
            assert hit.type == name and hit.certainty == Certainty.DECODED
            assert int(hit.facts["checked_words"]) >= 4


@pytest.mark.parametrize("scattered", [True, False])
@pytest.mark.parametrize("pager", ["pocsag", "flex"])
def test_a_partial_batch_needs_consecutive_checked_words(scattered: bool, pager: str) -> None:
    from airsweeper.synth.paging import partial_batch, partial_flex

    if pager == "pocsag":
        make, expected, detector = partial_batch, 8, module.Pocsag()
    else:
        make, expected, detector = partial_flex, 5, module.Flex()
    iq = make(np.random.default_rng(2), scattered=scattered)
    seconds = iq.size / 48_000
    spans = (Span(0, seconds),)
    # The candidate search identified only short bursts within the channel.
    bursts = tuple(Span(i / 20, i / 20 + 0.025) for i in range(4))
    candidate = Candidate(0, -7500, 7500, 0, 20, -30, 0.5, bursts)
    channel = Channel(candidate, 48_000, iq, spans, 0.0001)
    hits = list(detector.examine(channel, Context(0, 48_000, seconds)))
    assert [hit.facts["checked_words"] for hit in hits] == ([] if scattered else [expected])


@pytest.mark.parametrize("pager", ["pocsag", "flex", "ermes"])
def test_a_louder_interval_does_not_mute_continuous_paging(pager: str) -> None:
    from airsweeper.synth.scene import mix

    rate, seconds = 50_000, 5
    samples = mix(
        [Placement(generators()[pager], -850, 25)], 0, rate, seconds, np.random.default_rng(42)
    )
    spans = (Span(0, seconds),)
    candidate = Candidate(0, -7500, 7500, 0, 20, -30, 1, spans)
    detector = next(d for d in module.DETECTORS if d.name == pager)

    def read(iq: IQ) -> Evidence:
        channel = Channel(candidate, rate, iq, spans, 0.0001)
        (hit,) = detector.examine(channel, Context(0, rate, seconds))
        return hit

    expected = read(samples)
    samples[rate : rate + rate // 4] *= 5
    assert read(samples).facts == expected.facts


@pytest.mark.parametrize("offset", [-9000, 9000])
@pytest.mark.parametrize("pager", ["pocsag", "flex", "ermes"])
def test_noise_around_a_short_burst_does_not_move_its_carrier(pager: str, offset: int) -> None:
    from airsweeper.synth.scene import mix

    rate, seconds, total = 50_000, 2, 20
    burst = mix(
        [Placement(generators()[pager], offset, 25)], 0, rate, seconds, np.random.default_rng(42)
    )
    rng = np.random.default_rng(7)
    level = float(np.sqrt(np.mean(np.abs(burst) ** 2) / 2)) * 0.05
    noise = level * (rng.standard_normal(rate * total) + 1j * rng.standard_normal(rate * total))
    padded = noise.astype(np.complex64)
    padded[rate * 8 : rate * (8 + seconds)] += burst
    detector = next(d for d in module.DETECTORS if d.name == pager)

    def read(iq: IQ, start: int, length: int) -> Evidence:
        spans = (Span(start, start + seconds),)
        candidate = Candidate(0, offset - 7500, offset + 7500, 0, 20, -30, 1, spans)
        channel = Channel(candidate, rate, iq, spans, 0.0001)
        (hit,) = detector.examine(channel, Context(0, rate, length))
        return hit

    alone, noisy = read(burst, 0, seconds), read(padded, 8, total)
    assert noisy.facts.get("checked_words") == alone.facts.get("checked_words")
    assert noisy.facts["deviation"] == pytest.approx(alone.facts["deviation"], abs=100)


@pytest.mark.parametrize(
    ("exact", "errors", "ok"),
    [(4, 0, True), (3, 0, False), (4, 1, False), (5, 1, True), (5, 2, False)],
)
def test_weak_batch(exact: int, errors: int, ok: bool) -> None:
    from airsweeper.synth.paging import weak_batch

    rng = np.random.default_rng(11)
    iq = weak_batch(rng, exact, errors)
    iq *= np.exp(2j * np.pi * 350 * np.arange(iq.size) / 48000)
    iq += 0.37 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
    spans = (Span(0, iq.size / 48000),)
    candidate = Candidate(0, -6500, 6500, 0, 20, -30, 1, spans)
    channel = Channel(candidate, 48000, iq, spans, 0.05)
    hits = list(module.Pocsag().examine(channel, Context(0, 48000, 2)))
    assert [hit.facts["checked_words"] for hit in hits] == ([exact] if ok else [])
    assert all(hit.certainty == Certainty.DECODED and not hit.content for hit in hits)


@pytest.mark.parametrize("offset", [-10000, 10000, None])
def test_weak_batch_rejects_neighbours_and_noise(offset: int | None) -> None:
    from airsweeper.synth.paging import weak_batch

    rng = np.random.default_rng(9)
    iq = weak_batch(rng, 6)
    if offset is None:
        iq[:] = 0
    else:
        iq *= np.exp(2j * np.pi * offset * np.arange(iq.size) / 48000)
    iq += 0.1 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
    spans = (Span(0, iq.size / 48000),)
    candidate = Candidate(0, -6500, 6500, 0, 20, -30, 1, spans)
    channel = Channel(candidate, 48000, iq, spans, 0.01)
    assert module.Pocsag()._tone_batch(channel) is None


def test_tone_reader_recovers_a_word_between_coarse_phases() -> None:
    from airsweeper.synth.paging import weak_batch

    rng = np.random.default_rng(0)
    iq = weak_batch(rng, 16)
    iq *= np.exp(2j * np.pi * 350 * np.arange(iq.size) / 48000)
    iq += 1.72 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
    spans = (Span(0, iq.size / 48000),)
    candidate = Candidate(0, -6500, 6500, 0, 20, -30, 1, spans)
    channel = Channel(candidate, 48000, iq, spans, 0.01)
    hit = module.Pocsag()._tone_batch(channel)
    assert hit and int(hit.facts["checked_words"]) >= 13
