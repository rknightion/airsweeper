"""Digital voice modes, all from generated signals."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import numpy as np
import pytest

from airsweeper.catalogue import Observed
from airsweeper.model import Certainty
from airsweeper.synth import fourfsk, generators
from airsweeper.synth.base import IQ, Generator, fm, fsk4, speech, unit
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence

CENTRE = 435_000_000
ONLY = ["fourfsk"]


def scene(
    makers: dict[str, Generator], seconds: float = 2.0, snr_db: float = 20
) -> dict[str, Observed]:
    """Several signals side by side, 100 kHz apart, and what was found at each place."""
    first = CENTRE - 50_000 * (len(makers) - 1)
    places = {name: first + 100_000 * index for index, name in enumerate(makers)}
    placed = [Placement(maker, places[name], snr_db) for name, maker in makers.items()]
    seen = analyse(placed, CENTRE + 20_000, seconds, detectors=ONLY)
    out = {}
    for name, hz in places.items():
        near = [o for o in seen if abs(o.candidate.centre_hz - hz) < 20_000]
        assert near, f"{name} was not found"
        out[name] = max(near, key=lambda o: (o.named.certainty, o.candidate.snr_db))
    return out


def variant(
    name: str, make: Callable[[np.random.Generator, float], IQ], **changes: float
) -> Generator:
    return replace(generators()[name], make=make, **changes)


def make_fm_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(2500 * speech(rng, round(seconds * 48_000), 48_000), 48_000)


def make_am_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return unit((1 + 0.7 * speech(rng, round(seconds * 48_000), 48_000)).astype(np.complex64))


def make_carrier(rng: np.random.Generator, seconds: float) -> IQ:
    return np.ones(round(seconds * 48_000), np.complex64)


@pytest.mark.parametrize("name", ["dmr", "p25-1", "ysf", "dstar", "m17"])
def test_decoded(name: str) -> None:
    observed = assert_named(name, Certainty.DECODED, detectors=ONLY)
    found = evidence(observed, name)
    assert found is not None
    assert found.facts["carries"] == "voice"


@pytest.mark.parametrize("name", ["dpmr", "nxdn", "p25-2"])
def test_measured(name: str) -> None:
    assert_named(name, Certainty.MEASURED, detectors=ONLY)


def upside_down(make: Callable[[np.random.Generator, float], IQ]) -> Callable:
    return lambda rng, seconds: np.conj(make(rng, seconds))


def test_other_forms() -> None:
    """Forms that the generator list does not show, and signals with their spectrum turned over."""
    found = scene(
        {
            "dmr base": variant("dmr", fourfsk.make_dmr_base),
            "dmr mobile": variant("dmr", fourfsk.make_dmr_mobile),
            "dmr turned": variant("dmr", upside_down(fourfsk.make_dmr_base)),
            "nxdn wide": variant("nxdn", fourfsk.make_nxdn_wide, width_hz=8300),
            "nxdn turned": variant("nxdn", upside_down(fourfsk.make_nxdn)),
            "p25-1 turned": variant("p25-1", upside_down(fourfsk.make_p25_1)),
            "ysf turned": variant("ysf", upside_down(fourfsk.make_ysf)),
            "m17 turned": variant("m17", upside_down(fourfsk.make_m17)),
            "dstar turned": variant("dstar", upside_down(fourfsk.make_dstar)),
            "dstar late": variant("dstar", fourfsk.make_dstar_middle),
        }
    )
    for name, observed in found.items():
        wanted = name.split()[0]
        assert observed.named.type == wanted, name
        measured = wanted == "nxdn" or name == "dstar late"
        assert observed.named.certainty == (Certainty.MEASURED if measured else Certainty.DECODED)
    roles = {}
    for name in ("dmr base", "dmr mobile", "dmr turned"):
        best = evidence(found[name], "dmr")
        assert best is not None
        assert best.facts["encrypted"] is False
        roles[name] = best.facts["role"]
    assert roles == {"dmr base": "base", "dmr mobile": "mobile", "dmr turned": "base"}


def test_private_calls() -> None:
    def private_dmr(rng: np.random.Generator, seconds: float) -> IQ:
        return fourfsk.make_dmr_base(rng, seconds, 0x40)

    def private_p25(rng: np.random.Generator, seconds: float) -> IQ:
        return fourfsk.make_p25_1(rng, seconds, 0x84)

    found = scene({"dmr": variant("dmr", private_dmr), "p25-1": variant("p25-1", private_p25)})
    for name, observed in found.items():
        best = evidence(observed, name)
        assert best is not None
        assert best.facts["encrypted"] is True


def test_steady_tones_are_not_sync_words() -> None:
    """The sync words of D-STAR and EDACS are mostly 1010..., as a tone on FM is."""

    def alternating(rng: np.random.Generator, seconds: float) -> IQ:
        time = np.arange(round(seconds * 48_000)) / 48_000
        return fm(1500 * np.sin(2 * np.pi * 2400 * time), 48_000)

    maker = Generator("dmr", 48_000, 8000, (CENTRE, CENTRE), alternating)
    assert not [f for f in scene({"tone": maker})["tone"].findings if f.evidence or f.error]


def test_unknown_mode_gets_the_parent() -> None:
    """4-level FSK or GMSK with random symbols: the kind of signal is clear, the system is not."""

    def make(rate: int, inner: float) -> Generator:
        def build(rng: np.random.Generator, seconds: float) -> IQ:
            levels = rng.choice([-3.0, -1.0, 1.0, 3.0], round(seconds * rate) + 1)
            return fsk4(levels, 48_000 // rate, 48_000, inner, 0.2)

        return Generator("dmr", 48_000, 8000 if rate > 2400 else 4000, (CENTRE, CENTRE), build)

    found = scene({"2400": make(2400, 350), "4800": make(4800, 648), "6000": make(6000, 750)})
    for name, observed in found.items():
        assert observed.named.type == "digital-voice", name
        assert observed.named.certainty == Certainty.MEASURED
        best = evidence(observed, "digital-voice")
        assert best is not None
        assert best.facts["symbol_rate"] == int(name)


def test_silent_on_everything_else() -> None:
    others = {
        "fm": Generator("dmr", 48_000, 9000, (CENTRE, CENTRE), make_fm_voice),
        "am": Generator("dmr", 48_000, 6000, (CENTRE, CENTRE), make_am_voice),
        "carrier": Generator("dmr", 48_000, 3000, (CENTRE, CENTRE), make_carrier),
    }
    for name in ("dmr-tier3", "p25-control", "mpt1327", "edacs", "smartnet"):
        others[name] = generators()[name]
    for name, observed in scene(others).items():
        assert not [f.error for f in observed.findings if f.error], name
        assert not [f.evidence for f in observed.findings if f.evidence], name


def test_silent_on_noise() -> None:
    assert not [o for o in analyse([], CENTRE, 2.0, detectors=ONLY) if o.named.type]


def test_noise_in_a_channel() -> None:
    """Noise that did become a candidate: a hump of it, as wide as a voice channel."""

    def hump(rng: np.random.Generator, seconds: float) -> IQ:
        count = round(seconds * 48_000)
        noise = np.fft.fft(rng.standard_normal(count) + 1j * rng.standard_normal(count))
        noise[np.abs(np.fft.fftfreq(count, 1 / 48_000)) > 4000] = 0
        return unit(np.fft.ifft(noise))

    maker = Generator("dmr", 48_000, 8000, (CENTRE, CENTRE), hump)
    for observed in scene({str(index): maker for index in range(4)}).values():
        assert not [f for f in observed.findings if f.evidence or f.error]


def test_generators_match_published_words() -> None:
    """Code words printed in the standards, so that a shared mistake cannot hide."""
    # TS 102 361-1 figure D.1, first and last rows of the coded idle message
    idle = fourfsk.bptc(fourfsk.IDLE)[np.arange(1, 196) * 181 % 196].reshape(13, 15)
    assert "".join(map(str, idle[0])) == "000111111110100"
    assert "".join(map(str, idle[12])) == "010010101110110"
    # TS 102 361-1 table B.18 and TIA-102.BAAA-A table 5-6, first rows
    assert fourfsk.reed_solomon([1] + [0] * 8, 3, 8, 0x11D)[9:] == [0x1C, 0xBC, 0xFD]
    assert fourfsk.reed_solomon([1] + [0] * 15, 8, 6, 0x43)[16:18] == [0o51, 0o45]


@pytest.mark.parametrize("errors", [0, 2])
def test_isolated_dmr_beacon_needs_exact_sync(errors: int) -> None:
    from functools import partial

    beacon = variant("dmr", partial(fourfsk.dmr_beacon, errors=errors))
    placed = [Placement(beacon, CENTRE + 101_375, 24, drift_hz=400)]
    seen = analyse(placed, CENTRE, 0.4, detectors=ONLY)
    assert seen and not any(f.error for o in seen for f in o.findings)
    hits = [f.evidence for o in seen for f in o.findings if f.evidence]
    if errors:
        assert not hits
    else:
        (hit,) = hits
        assert (hit.type, hit.certainty) == ("dmr", Certainty.MEASURED)
        assert hit.facts["role"] == "base" and hit.facts["syncs"] == 1
        assert "carries" not in hit.facts


def test_no_dmr_sync_on_noise() -> None:
    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.detectors.fourfsk import DigitalVoice
    from airsweeper.model import Candidate, Span
    from airsweeper.synth.scene import mix

    spans = (Span(0, 2),)
    candidate = Candidate(0, -5000, 5000, 0, 6, -30, 1, spans)
    iq = mix([], 0, 48_000, 2, np.random.default_rng(42))
    channel = Channel(candidate, 48_000, iq, spans, 0.0001)
    assert not list(DigitalVoice().examine(channel, Context(0, 48_000, 2)))
