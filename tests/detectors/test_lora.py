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


@pytest.mark.parametrize("inverted", [False, True])
@pytest.mark.parametrize("bandwidth", [62_500, 125_000, 250_000])
@pytest.mark.parametrize("factor", [5, 6])
def test_short_chirps(bandwidth: int, factor: int, inverted: bool) -> None:
    wave = make("lora", bandwidth, (factor,), 0x12, 12, (0, 0), inverted)
    seen = harness.analyse(
        [Placement(wave, 868_150_000, 20.0)], 868_400_000, 1.0, rate_hz=RATE, detectors=MINE
    )
    found = [f.evidence for o in seen for f in o.findings if f.evidence]
    assert [(e.type, e.facts["bandwidth"], e.facts["factor"]) for e in found] == [
        ("lora", bandwidth, factor)
    ]
    assert "sync" not in found[0].facts  # it cannot be told from others


def _names(wave: Generator, hz: int, seed: int = 0) -> list[tuple[str | None, Certainty]]:
    seen = harness.analyse(
        [Placement(wave, hz, 20.0)], hz + 200_000, 1.5, seed, rate_hz=RATE, detectors=MINE
    )
    levels = {e.type: e.certainty for o in seen for f in o.findings if (e := f.evidence)}
    assert levels["lora"] == Certainty.MEASURED  # always, whatever the network
    return [(o.named.type, o.named.certainty) for o in seen if o.named.type]


@pytest.mark.parametrize(
    ("network", "hz", "bandwidth", "factor", "sync"),
    [
        ("meshcore", 869_618_000, 62_500, 8, 0x12),
        ("lorawan", 868_100_000, 125_000, 7, 0x34),
        ("lorawan", 868_500_000, 125_000, 10, 0x34),
        ("lorawan", 867_900_000, 125_000, 9, 0x34),
        ("lorawan", 869_525_000, 125_000, 9, 0x34),
    ],
)
def test_networks_need_their_exact_settings(
    network: str, hz: int, bandwidth: int, factor: int, sync: int
) -> None:
    def named(
        hz: int = hz, bandwidth: int = bandwidth, factor: int = factor, sync: int = sync
    ) -> list[tuple[str | None, Certainty]]:
        return _names(make("lora", bandwidth, (factor,), sync, 12, (0, 0)), hz)

    lora = [("lora", Certainty.MEASURED)]
    assert named() == [(network, Certainty.LIKELY)]
    assert named(hz=hz + 6_000) == [(network, Certainty.LIKELY)]  # a cheap crystal
    assert named(hz=hz + 50_000) == lora
    assert named(bandwidth=2 * bandwidth) == lora
    assert named(sync=0x35) == lora
    if network == "meshcore":  # LoRaWAN may use any factor from 7
        assert named(factor=9) == lora


def test_a_downlink_is_lorawan_as_well() -> None:
    wave = make("lora", 125_000, (9,), 0x34, 8, (0, 0), inverted=True)
    assert _names(wave, 868_300_000) == [("lorawan", Certainty.LIKELY)]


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


@pytest.mark.parametrize("factor", [5, 6, 7, 9, 12])
@pytest.mark.parametrize("damaged", [False, True])
def test_explicit_header(factor: int, damaged: bool) -> None:
    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.detectors.lora import LoRa
    from airsweeper.model import Candidate, Span
    from airsweeper.synth.lora import packet

    rng = np.random.default_rng(21)
    iq = packet(list(range(19)), factor, 125000, 0x12, preamble=12, code_rate=3)
    if damaged:
        start = (16 if factor >= 7 else 18) * (2 << factor) + (1 << (factor - 1))
        iq[start : start + (8 << factor)] = 0
    iq *= np.exp(2j * np.pi * 2350 * np.arange(iq.size) / 250000)
    iq += 0.12 * (rng.normal(size=iq.size) + 1j * rng.normal(size=iq.size))
    spans = (Span(0, iq.size / 250000),)
    candidate = Candidate(0, -62500, 62500, 0, 20, -30, 1, spans)
    channel = Channel(candidate, 250000, iq, spans, 0.01)
    (hit,) = LoRa().examine(channel, Context(0, 250000, 1))
    assert hit.certainty == Certainty.MEASURED
    if damaged:
        assert "payload_bytes" not in hit.facts
    else:
        assert hit.facts["payload_bytes"] == 19
        assert hit.facts["coding_rate"] == "4/7"


def test_header_repairs_only_one_chirp() -> None:
    from airsweeper.detectors.lora import _header
    from airsweeper.synth.lora import symbols

    lines = np.array(symbols(list(range(9)), 7, 125000, 2)[:8])
    lines[1] ^= 4
    assert _header(lines, 7) == (9, 2, True)
    lines[2] ^= 4
    assert _header(lines, 7) is None
