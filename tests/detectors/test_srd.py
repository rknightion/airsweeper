"""Wireless M-Bus, Z-Wave, Sigfox and the devices that are known only by their pulses."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.detectors import srd
from airsweeper.model import Certainty
from airsweeper.synth import generators
from airsweeper.synth.base import (
    IQ,
    Generator,
    dibits_to_levels,
    fm,
    fsk4,
    random_bits,
    rrc_taps,
    shape,
    speech,
    unit,
)
from airsweeper.synth.scene import Placement
from airsweeper.synth.srd import ccitt_whitened, sigfox, wmbus, x3d, zigbee, zwave
from tests import harness

MINE = ["srd", "srd-split", "sigfox"]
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


def _psk(rng: np.random.Generator, seconds: float) -> IQ:
    turns = np.cumsum(rng.choice([1, 3, 5, 7], round(seconds * 9600)))
    return unit(shape(np.exp(1j * np.pi / 4 * turns), 8, rrc_taps(8, 0.35)))


def _fsk4(rng: np.random.Generator, seconds: float) -> IQ:
    levels = dibits_to_levels(random_bits(rng, 2 * round(seconds * 4800)))
    return fsk4(levels, 10, AUDIO, 648, 0.2)


PLAIN = (
    Generator("fm-voice", AUDIO, 9_000, (0, 0), _fm_voice),
    Generator("am-voice", AUDIO, 6_000, (0, 0), _am_voice),
    Generator("bare-carrier", AUDIO, 1_000, (0, 0), _carrier),
    Generator("noise", 150_000, 150_000, (0, 0), _noise),
)


def _found(wave: Generator, seconds: float) -> list[tuple[str, Certainty, dict[str, object]]]:
    """What is reported, at the level it is reported, for one generated signal."""
    seen = harness.analyse(
        [Placement(wave, 868_300_000, 20.0)], 868_500_000, seconds, rate_hz=RATE, detectors=MINE
    )
    kept = [f.evidence for o in seen for f in o.findings if f.evidence]
    return [(e.type, e.certainty, dict(e.facts)) for e in kept]


@pytest.mark.parametrize(
    ("type_id", "certainty"),
    [
        ("wmbus", Certainty.DECODED),
        ("zwave", Certainty.DECODED),
        ("x3d", Certainty.DECODED),
        ("zigbee-subghz", Certainty.MEASURED),
        ("fsk-2504", Certainty.MEASURED),
        ("sigfox", Certainty.MEASURED),
        ("ook-device", Certainty.MEASURED),
        ("fsk-device", Certainty.MEASURED),
        ("data", Certainty.MEASURED),
    ],
)
def test_named(type_id: str, certainty: Certainty) -> None:
    seen = harness.assert_named(type_id, certainty, detectors=MINE, rate_hz=RATE)
    assert seen.named.type == type_id


@pytest.mark.parametrize("mode", ["S", "T", "C"])
def test_wireless_mbus_mode_and_encryption(mode: str) -> None:
    found = _found(wmbus((mode,)), 1.5)
    assert found
    assert {(kind, level) for kind, level, _ in found} == {("wmbus", Certainty.DECODED)}
    assert {facts["mode"] for _, _, facts in found} == {mode}
    assert any(facts.get("encrypted") is True for _, _, facts in found)


@pytest.mark.parametrize(("mode", "rate"), [("R1", 19_200), ("R2", 40_000)])
def test_zwave_slow_rates(mode: str, rate: int) -> None:
    found = _found(zwave(mode), 1.5)
    assert {(kind, level) for kind, level, _ in found} == {("zwave", Certainty.DECODED)}
    for _, _, facts in found:
        assert facts["mode"] == mode
        assert facts["rate"] == pytest.approx(rate, rel=0.002)


def test_whitening_matches_the_published_sequence() -> None:
    # NXP AN5070, clause 5.2; also in the tests of rtl_433
    start = bytes.fromhex("ff87b859b7a1cc24575e4b9c0ee9ea50")
    assert bytes(ccitt_whitened([0] * 16)) == start
    assert np.packbits(srd._whitening(128)).tobytes() == start


@pytest.mark.parametrize("message", range(5))
@pytest.mark.parametrize("snr_db", [15.0, 35.0])
def test_x3d_kind_of_message(message: int, snr_db: float) -> None:
    placed = [Placement(x3d((message,)), 868_950_000, snr_db)]
    seen = harness.analyse(placed, 868_600_000, 1.0, message, detectors=MINE)
    named = [o for o in seen if o.named.type]
    # the two tones stand apart, and still make one signal
    assert [(o.named.type, o.named.certainty) for o in named] == [("x3d", Certainty.DECODED)]
    facts = harness.evidence(named[0], "x3d")
    assert facts is not None
    words = ("sensor", "standard", "setup", "beacon", "other")
    assert facts.facts["message"] == words[message]
    assert facts.facts["rate"] == pytest.approx(40_000, rel=0.002)
    assert set(facts.facts) <= {"rate", "frames", "message", "carries"}


def test_x3d_with_a_wrong_checksum_is_not_decoded() -> None:
    def spoilt(rng: np.random.Generator, seconds: float) -> IQ:
        iq = x3d((1,)).make(rng, seconds)
        # turn three bits over near the end of each frame
        on = np.flatnonzero(np.diff(np.concatenate([[0], np.abs(iq) > 0, [0]]).astype(int)) < 0)
        for stop in on:
            iq[stop - 1000 : stop - 940] = np.conj(iq[stop - 1000 : stop - 940])
        return iq

    wave = Generator("x3d", 800_000, 220_000, (0, 0), spoilt)
    found = _found(wave, 1.5)
    assert {(kind, level) for kind, level, _ in found} == {("x3d", Certainty.MEASURED)}
    assert not any("message" in facts for _, _, facts in found)


@pytest.mark.parametrize("error", [-0.01, 0, 0.01])
@pytest.mark.parametrize("bad", [False, True])
def test_zigbee_frame_check(error: float, bad: bool) -> None:
    from dataclasses import replace

    wave = zigbee(checked=True, bad=bad)
    wave = replace(wave, rate_hz=wave.rate_hz * (1 + error))
    hz = 867_250_000
    seen = harness.analyse([Placement(wave, hz + 5500, 20)], hz + 300_000, 1.0, detectors=MINE)
    (entry,) = [o for o in seen if o.named.type == "zigbee-subghz"]
    result = harness.evidence(entry, "zigbee-subghz")
    assert result is not None
    if bad:
        assert result.certainty == Certainty.MEASURED
        assert "bytes" not in result.facts
    else:
        assert result.certainty == Certainty.DECODED
        assert result.facts["bytes"] == 127
        assert set(result.facts) == {"bytes", "carries", "frames", "rate", "mode"}
        assert result.facts["mode"] == "KERMIT"


@pytest.mark.parametrize("hz", [863_250_000, 868_050_000, 870_250_000, 875_650_000, 915_350_000])
@pytest.mark.parametrize("snr_db", [12.0, 35.0])
def test_zigbee_on_its_channels(hz: int, snr_db: float) -> None:
    seen = harness.analyse(
        [Placement(zigbee(), hz + 15_000, snr_db)], hz + 300_000, 1.0, detectors=MINE
    )
    named = [o for o in seen if o.named.type]
    assert [(o.named.type, o.named.certainty) for o in named] == [
        ("zigbee-subghz", Certainty.MEASURED)
    ]
    facts = harness.evidence(named[0], "zigbee-subghz")
    assert facts is not None
    assert facts.facts["rate"] == pytest.approx(100_000, rel=0.002)
    assert set(facts.facts) <= {"rate", "frames", "carries"}


@pytest.mark.parametrize(
    ("wave", "hz"),
    [
        (zigbee(), 867_300_000),  # between two channels
        (
            zigbee(index=0.5),
            867_300_000,
        ),  # the European plan of IEEE 802.15.4, 50 kHz beside this one
        (zigbee(), 876_050_000),  # above the last channel
        (zigbee(marker=0x7A0E), 867_250_000),  # a coded frame, which the meters do not use
        (wmbus(("T", "C")), 868_850_000),
        (zwave("R3"), 869_850_000),
        (x3d(), 868_850_000),
        (generators()["fsk-device"], 867_250_000),
    ],
)
def test_zigbee_needs_channel_and_marker(wave: Generator, hz: int) -> None:
    for seed in range(3):
        seen = harness.analyse([Placement(wave, hz, 20.0)], hz + 300_000, 1.0, seed, detectors=MINE)
        assert "zigbee-subghz" not in {
            f.evidence.type for o in seen for f in o.findings if f.evidence
        }


def test_sigfox_at_600_baud() -> None:
    found = _found(sigfox(600, (0, 1, 2)), 2.0)
    assert [(kind, facts["rate"]) for kind, _, facts in found] == [("sigfox", 600)]


@pytest.mark.parametrize(
    ("wave", "modulation", "rate"),
    [
        (Generator("data", 76_800, 13_000, (0, 0), _psk), "PSK", 9600),
        (Generator("data", AUDIO, 8_600, (0, 0), _fsk4), "4-FSK", 4800),
    ],
)
def test_unknown_data_link(wave: Generator, modulation: str, rate: int) -> None:
    found = _found(wave, 2.0)
    assert [(kind, facts["modulation"]) for kind, _, facts in found] == [("data", modulation)]
    assert found[0][2]["rate"] == pytest.approx(rate, rel=0.002)


def test_nothing_on_other_signals() -> None:
    others = [generators()["lora"], generators()["meshtastic"], *PLAIN]
    placed = [Placement(wave, 432_050_000 + 370_000 * n, 22.0) for n, wave in enumerate(others)]
    seen = harness.analyse(placed, 433_000_000, 1.5, detectors=MINE)
    assert len(seen) >= len(others)
    kept = [f.evidence for o in seen for f in o.findings if f.evidence]
    assert not [e for e in kept if e.certainty >= Certainty.MEASURED]
    assert not [f.error for o in seen for f in o.findings if f.error]


def test_devices_of_other_makers_are_no_mbus_or_zwave() -> None:
    known = generators()
    names = [f"sensor-{kind}" for kind in ("weather", "tyre", "remote", "alarm", "other")]
    placed = [
        Placement(known[name], 432_200_000 + 400_000 * n, 22.0) for n, name in enumerate(names)
    ]
    seen = harness.analyse(placed, 433_000_000, 1.5, detectors=MINE)
    kinds = {f.evidence.type for o in seen for f in o.findings if f.evidence}
    assert kinds <= {"ook-device", "fsk-device"}


def test_nothing_on_noise() -> None:
    seen = harness.analyse([], 868_000_000, 2.0, detectors=MINE)
    assert not [f for o in seen for f in o.findings]


@pytest.mark.parametrize(
    ("name", "mode", "size"),
    [
        ("ramses2", "sum-zero", 19),
        ("toyota-tpms", "CRC-8", 9),
        ("si443x", "length", 29),
        ("telemetry-crc8", "MAXIM-DOW", 11),
        ("e9ca", "PN9", 23),
        ("paired-fsk", "IBM-3740", 43),
        ("paired-2400", "sum8", 12),
        ("cc-76800", "CMS", 39),
        ("mbus-n-b", "B", 42),
        ("fhss-23000", "ARC", 64),
        ("mbus-2400", "A", 51),
        ("v23-kermit", "KERMIT", 15),
    ],
)
def test_checked_packet(name: str, mode: str, size: int) -> None:
    observed = harness.assert_named(name, Certainty.DECODED, detectors=MINE, rate_hz=RATE)
    hit = harness.evidence(observed, name)
    assert hit and not hit.content
    assert hit.facts["mode"] == mode and hit.facts["bytes"] == size
    assert int(hit.facts["frames"]) >= 1
    allowed = {"mode", "bytes", "rate", "frames", "message", "carries"}
    if name == "mbus-2400":
        assert hit.facts["good_blocks"] == hit.facts["blocks"] == 4
        allowed.update(("blocks", "good_blocks"))
    if name == "mbus-n-b":
        assert hit.facts["good_blocks"] == hit.facts["blocks"] == 1
        allowed.update(("blocks", "good_blocks"))
    assert set(hit.facts) <= allowed


@pytest.mark.parametrize(
    "name",
    [
        "ramses2",
        "toyota-tpms",
        "si443x",
        "telemetry-crc8",
        "x3d",
        "e9ca",
        "paired-fsk",
        "cc-76800",
        "fsk-2504",
        "mbus-n-b",
        "paired-2400",
        "fhss-23000",
        "mbus-2400",
        "v23-kermit",
    ],
)
def test_packet_with_tuning_error_and_lookalikes(name: str) -> None:
    from functools import partial

    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.model import Candidate, Span
    from airsweeper.synth import srd as synth
    from airsweeper.synth.scene import mix

    generator = generators()[name]
    rate = 25_000 if name in {"v23-kermit", "mbus-n-b", "mbus-2400"} else 500_000
    seconds = 0.35 if name in {"mbus-2400", "mbus-n-b"} else 0.25
    width = int(generator.width_hz)
    spans = (Span(0, seconds),)
    candidate = Candidate(0, -width // 2, width // 2, 0, 20, -30, 1, spans)

    def read(wave: Generator | None) -> list:
        error = 900 if rate == 25_000 else 3250
        places = [Placement(wave, error, 20)] if wave else []
        iq = mix(places, 0, rate, seconds, np.random.default_rng(10))
        channel = Channel(candidate, rate, iq, spans, 0.0001)
        return [
            hit
            for hit in srd.ShortRange().examine(channel, Context(0, rate, seconds))
            if hit.type == name
        ]

    assert not read(None)
    assert not read(generators()["fsk-device"])
    (hit,) = read(generator)
    assert hit.certainty == (Certainty.MEASURED if name == "fsk-2504" else Certainty.DECODED)
    if name == "x3d":
        return

    from dataclasses import replace

    def packet(burst: synth.Burst) -> Generator:
        make = partial(synth.repeat, rate_hz=generator.rate_hz, burst=burst, pause_s=(1, 1))
        return replace(generator, make=make)

    makers = {
        "ramses2": synth.ramses,
        "toyota-tpms": synth.toyota,
        "si443x": synth.si443x,
        "telemetry-crc8": synth.telemetry,
        "e9ca": synth.e9ca,
        "paired-fsk": synth.paired_packet,
        "paired-2400": synth.paired_slow,
        "cc-76800": synth.cc_fast,
        "fsk-2504": synth.pattern,
        "mbus-n-b": synth.mbus_n_b,
        "fhss-23000": synth.hopper_packet,
        "mbus-2400": synth.mbus_2400,
        "v23-kermit": synth.v23,
    }
    assert not read(packet(partial(makers[name], bad=True)))
    if name == "ramses2":
        (variant,) = read(packet(partial(synth.ramses, variant=True)))
        assert variant.facts["mode"] == "sum-one"
    elif name == "toyota-tpms":
        assert not read(packet(partial(synth.toyota, inverse=False)))
    elif name == "si443x":
        (fixed,) = read(packet(partial(synth.si443x, baud=4800, length=False)))
        assert fixed.facts["mode"] == "fixed" and fixed.facts["rate"] == 4800
        assert not read(packet(partial(synth.si443x, length=False)))
    elif name == "paired-2400":
        assert not read(packet(partial(synth.paired_slow, lead=False)))
    elif name == "cc-76800":
        assert not read(packet(partial(synth.cc_fast, repeated=False)))
        assert not read(packet(partial(synth.cc_fast, extra=True)))
        assert not read(packet(partial(synth.cc_fast, training=True)))
    elif name == "mbus-n-b":
        assert not read(packet(partial(synth.mbus_n_b, size=10)))
    elif name == "paired-fsk":
        assert not read(packet(partial(synth.paired_packet, length=41)))
        assert not read(packet(partial(synth.paired_packet, lead=False)))

        # An unrelated short burst must not set the threshold for the whole cut.
        def mixed(rng: np.random.Generator) -> IQ:
            frame = synth.paired_packet(rng)
            return np.concatenate([frame, np.zeros(4096, np.complex64), 5 * frame[:3072]])

        assert read(packet(mixed))
    elif name == "fhss-23000":
        assert not read(packet(partial(synth.hopper_packet, length=63)))
        assert not read(packet(partial(synth.hopper_packet, stuck_low=True)))
    elif name == "mbus-2400":
        (partial_hit,) = read(packet(partial(synth.mbus_2400, damage_last=True)))
        assert partial_hit.facts["good_blocks"] == 3
        assert partial_hit.facts["blocks"] == 4


@pytest.mark.parametrize("step", [1, 2])
def test_telemetry_keeps_only_counter_continuity(step: int) -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.synth.srd import telemetry_series

    generator = replace(generators()["telemetry-crc8"], make=partial(telemetry_series, step=step))
    found = _found(generator, 3.9)
    packets = [facts for kind, _, facts in found if kind == "telemetry-crc8"]
    assert packets and packets[0]["frames"] == 2
    assert packets[0]["sequence_continues"] is (step == 1)
    assert set(packets[0]) == {"rate", "frames", "bytes", "mode", "carries", "sequence_continues"}


def test_tones_of_checked_telemetry_get_no_separate_name() -> None:
    near, seen = harness.one("telemetry-crc8", 20, seed=20001, detectors=MINE)
    assert near and near.named.type == "telemetry-crc8"
    assert near.named.certainty == Certainty.DECODED
    assert [o.named.type for o in seen if o.named.type] == ["telemetry-crc8"]


@pytest.mark.parametrize("seed", [20001, 20003])
def test_repeated_fsk_with_apparent_pulses_or_split_tones(seed: int) -> None:
    seen = harness.assert_named("fsk-device", Certainty.MEASURED, seed=seed, detectors=MINE)
    hit = harness.evidence(seen, "fsk-device")
    assert hit and hit.facts["rate"] == pytest.approx(19_200, rel=0.005)


@pytest.mark.parametrize("malformed", [False, True])
def test_ramses_length_after_one_address_and_one_parameter(malformed: bool) -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.synth.srd import ramses, repeat

    generator = generators()["ramses2"]
    burst = partial(ramses, header=0x16, bad_length=malformed)
    make = partial(repeat, rate_hz=generator.rate_hz, burst=burst, pause_s=(1, 1))
    seen = _found(replace(generator, make=make), 1.0)
    matches = {(level, facts.get("bytes")) for kind, level, facts in seen if kind == "ramses2"}
    assert matches == (set() if malformed else {(Certainty.DECODED, 17)})


@pytest.mark.parametrize("error", [-0.01, 0.0, 0.005, 0.01])
@pytest.mark.parametrize(
    ("name", "baud", "size"),
    [
        ("ramses2", 38_400, 75),
        ("toyota-tpms", 19_230, 9),
        ("si443x", 9600, 29),
        ("si443x", 9600, 260),
        ("si443x", 4800, 255),
        ("telemetry-crc8", 2420.25, 11),
        ("e9ca", 10_000, 255),
        ("paired-fsk", 19_200, 43),
        ("paired-2400", 2400, 12),
        ("cc-76800", 76800, 255),
        ("fsk-2504", 100000, 16),
        ("mbus-n-b", 2400, 256),
        ("mbus-n-b", 4800, 256),
        ("fhss-23000", 23_000, 64),
        ("mbus-2400", 2400, 255),
        ("v23-kermit", 1200, 118),
    ],
)
def test_packet_clock_tolerance(name: str, baud: float, size: int, error: float) -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.model import Candidate, Span
    from airsweeper.synth import srd as synth
    from airsweeper.synth.scene import mix

    generator = generators()[name]
    makers = {
        "e9ca": partial(synth.e9ca, payload=255),
        "cc-76800": partial(synth.cc_fast, payload=255),
        "fsk-2504": synth.pattern,
        "paired-2400": synth.paired_slow,
        "mbus-n-b": partial(synth.mbus_n_b, size=256, baud=int(baud)),
        "paired-fsk": synth.paired_packet,
        "fhss-23000": synth.hopper_packet,
        "mbus-2400": partial(synth.mbus_2400, length=255),
        "v23-kermit": partial(synth.v23, payload=115),
        "ramses2": partial(synth.ramses, payload=64),
        "toyota-tpms": synth.toyota,
        "si443x": partial(synth.si443x, baud=int(baud), length=baud == 9600, payload=size - 5),
        "telemetry-crc8": synth.telemetry,
    }
    make = partial(synth.repeat, rate_hz=generator.rate_hz, burst=makers[name], pause_s=(2, 2))
    # Change the transmitter clock independently of the receiver sample rate.
    wave = replace(generator, make=make, rate_hz=generator.rate_hz * (1 + error))
    narrow = name in {"mbus-2400", "mbus-n-b", "v23-kermit"}
    rate, seconds = (25_000, 1.15) if narrow else (500_000, 0.55)
    width = int(generator.width_hz)
    spans = (Span(0, seconds),)
    candidate = Candidate(0, -width // 2, width // 2, 0, 20, -30, 1, spans)
    for places in ([], [Placement(wave, 900 if narrow else 3250, 20)]):
        iq = mix(places, 0, rate, seconds, np.random.default_rng(13))
        channel = Channel(candidate, rate, iq, spans, 0.0001)
        hits = list(srd.ShortRange().examine(channel, Context(0, rate, seconds)))
        if not places:
            assert not hits
            continue
        (hit,) = hits
        assert hit.type == name and hit.certainty == (
            Certainty.MEASURED if name == "fsk-2504" else Certainty.DECODED
        )
        assert hit.facts["bytes"] == size
        assert hit.facts["frames"] == 1
        assert hit.facts["rate"] == pytest.approx(baud * (1 + error), rel=0.001)
        if name in ("mbus-2400", "mbus-n-b"):
            blocks = 17 if name == "mbus-2400" else 2
            assert hit.facts["good_blocks"] == hit.facts["blocks"] == blocks


def test_short_hops_on_the_channel_grid_are_not_pagers() -> None:
    wave = generators()["fhss-23000"]
    low, high = wave.band_hz
    assert wave.raster_hz == 50_000
    assert high - low == 57 * wave.raster_hz
    channels = (low, low + 21 * wave.raster_hz, high)
    placed = [
        Placement(wave, hz + 9500, 20, start_s=i * 0.1, seconds=0.09)
        for i, hz in enumerate(channels)
    ]
    seen = harness.analyse(
        placed, 866_240_000, 0.4, rate_hz=4_800_000, detectors=[*MINE, "pocsag", "flex"]
    )
    named = [o for o in seen if o.named.type]
    assert len(named) == len(channels)
    for o, hz in zip(sorted(named, key=lambda o: o.candidate.centre_hz), channels, strict=True):
        assert o.named.type == "fhss-23000" and o.named.certainty == Certainty.DECODED
        assert o.candidate.low_hz < hz + 9500 < o.candidate.high_hz


@pytest.mark.parametrize("samples", [2626, 2627])
def test_slow_clock_stops_at_the_last_sample(samples: int) -> None:
    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.model import Candidate, Span

    # At 25 kS/s the final fractional symbol step can round up to the
    # length of the frequency track, for either 2400 or 1200 baud.
    rate = 25_000
    spans = (Span(0, samples / rate),)
    c = Candidate(0, -4500, 4500, 0, 20, -30, 1, spans)
    channel = Channel(c, rate, fm(np.zeros(samples), rate), spans, 0.0001)
    assert not list(srd.ShortRange().examine(channel, Context(0, rate, samples / rate)))


def test_hopper_cannot_borrow_checksum_bits_across_a_gap() -> None:
    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.model import Candidate, Span
    from airsweeper.synth.srd import hopper_packet

    iq = hopper_packet(np.random.default_rng(1))
    rate = 184_000
    # The last two symbols come from a separate visit to the channel.
    spans = (Span(0, (iq.size - 16) / rate), Span(1, 1 + 16 / rate))
    c = Candidate(0, -22500, 22500, 0, 20, -30, 0.03, spans)
    channel = Channel(c, rate, iq, spans, 0.0001)
    hits = srd.ShortRange().examine(channel, Context(0, rate, 2))
    assert not any(hit.type == "fhss-23000" for hit in hits)


@pytest.mark.parametrize("case", ["zero-crc", "ones-crc", "zero-body", "ones-body"])
@pytest.mark.parametrize("mode", ["length", "fixed", "ARC", "KERMIT"])
def test_crc_extremes_are_valid_only_on_nonconstant_bodies(mode: str, case: str) -> None:
    from airsweeper.synth import srd as synth

    # Independent vectors for CRC-16/BUYPASS, ARC and KERMIT. The last
    # two body octets give the desired CRC with the preceding test pattern.
    size, zero, ones = {
        "length": (15, "18ca", "f262"),
        "fixed": (15, "c4e0", "2e48"),
        "ARC": (58, "09ca", "5edf"),
        "KERMIT": (12, "75ad", "545e"),
    }[mode]
    valid = case.endswith("crc")
    if valid:
        body = [0xA5] * (size - 2) + list(bytes.fromhex(zero if case == "zero-crc" else ones))
        if mode == "length":
            body[4] = size - 5
    else:
        body = [0 if case == "zero-body" else 255] * size
    if mode == "ARC":
        bits = synth.hopper_bits([1, 2, 3, 64], body)
        accepted = srd._hopper_packet(bits)
        check = bits[-16:]
    elif mode == "KERMIT":
        bits = synth.v23_bits(body)
        accepted = bool(list(srd._v23(bits)))
        check = bits[-30:-10].reshape(2, 10)[:, 1:9].ravel()
    else:
        bits = synth.si443x_bits(body)
        frames = list(srd._si443x(bits, 9600 if mode == "length" else 4800))
        accepted = bool(frames)
        if valid:
            assert [(f.mode, f.size) for f in frames] == [(mode, size)]
        check = bits[-16:]
    if valid:
        assert np.all(check == int(case == "ones-crc"))
    assert accepted == valid


@pytest.mark.parametrize("seed", [7, 40])
def test_hopper_with_no_transitions_during_the_long_low_tone(seed: int) -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.model import Candidate, Span
    from airsweeper.synth import srd as synth
    from airsweeper.synth.scene import mix

    burst = partial(synth.hopper_packet, uninterrupted=True)
    make = partial(synth.repeat, rate_hz=184_000, burst=burst, pause_s=(2, 2))
    wave = replace(generators()["fhss-23000"], make=make)
    iq = mix([Placement(wave, 1500, 10)], 0, 100_000, 0.1, np.random.default_rng(seed))
    spans = (Span(0, 0.1),)
    candidate = Candidate(0, -22500, 22500, 0, 10, -30, 1, spans)
    channel = Channel(candidate, 100_000, iq, spans, 0.0001)
    (hit,) = srd.ShortRange().examine(channel, Context(0, 100_000, 0.1))
    assert hit.type == "fhss-23000" and hit.certainty == Certainty.DECODED
    assert hit.facts["frames"] == 1 and hit.facts["bytes"] == 64


@pytest.mark.parametrize("error", [-0.01, 0.0, 0.01])
@pytest.mark.parametrize("name", ["mbus-2400", "toyota-tpms"])
def test_short_lead_and_shared_sync(name: str, error: float) -> None:
    from dataclasses import replace
    from functools import partial

    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.model import Candidate, Span
    from airsweeper.synth import srd as synth
    from airsweeper.synth.scene import mix

    meter = name == "mbus-2400"
    gen = generators()[name]
    tx, rx = (48_000, 25_000) if meter else (480_000, 250_000)
    width = int(gen.width_hz)
    spans = (Span(0, 0.4),)
    c = Candidate(0, -width // 2, width // 2, 0, 20, -30, 1, spans)

    def read(burst: synth.Burst) -> list:
        make = partial(synth.repeat, rate_hz=tx, burst=burst, pause_s=(1, 1))
        wave = replace(gen, make=make, rate_hz=tx * (1 + error))
        iq = mix([Placement(wave, 850, 20)], 0, rx, 0.4, np.random.default_rng(11))
        channel = Channel(c, rx, iq, spans, 0.0001)
        return [h for h in srd.ShortRange().examine(channel, Context(0, rx, 0.4)) if h.type == name]

    burst = partial(synth.mbus_2400, short=True) if meter else partial(synth.toyota, shared=True)
    assert not read(partial(burst, bad=True))
    if meter:
        assert not read(partial(synth.mbus_2400, short=True, length=25, damage_last=True))
    else:
        assert not read(partial(synth.toyota, shared=True, inverse=False))
    (hit,) = read(burst)
    assert hit.certainty == Certainty.DECODED and hit.facts["frames"] == 1
    if meter:
        assert hit.facts["good_blocks"] == hit.facts["blocks"] == 4
    else:
        assert hit.facts["bytes"] == 9


@pytest.mark.parametrize("size", [128, 129, 130, 131, 256])
def test_format_b_requires_a_complete_second_block(size: int) -> None:
    from airsweeper.synth import srd as synth

    def check(frame: bytes, expected: bool) -> None:
        assert frame[0] == size - 1
        prefix = bytes.fromhex("5555555555f672")
        narrow = list(srd._mode_n_b(np.unpackbits(np.frombuffer(prefix + frame, np.uint8))))
        assert bool(narrow) == expected
        wide = srd._mbus(frame, "C", "B")
        assert bool(wide and wide.checked) == expected

    rng = np.random.default_rng(12)
    # A valid CRC over the entire telegram is sufficient only through byte 128.
    whole = [size - 1, *rng.bytes(size - 3)]
    check(bytes(whole + synth._mbus_crc(whole)), size == 128)
    first = [size - 1, *rng.bytes(125)]
    head = bytes(first + synth._mbus_crc(first))
    if size in (129, 130):
        check(head + bytes(size - 128), False)
        with pytest.raises(ValueError):
            synth.mbus_n_b(rng, size=size)
    if size >= 131:
        more = list(rng.bytes(size - 130))
        frame = head + bytes(more + synth._mbus_crc(more))
        check(frame, True)
        check(frame[:128], False)
        for index in (126, 128, size - 1):
            bad = bytearray(frame)
            bad[index] ^= 1
            check(bytes(bad), False)


@pytest.mark.parametrize("seed", [14, 15, 16, 17])
@pytest.mark.parametrize("offset", [0, 8500, 90000])
def test_r2_shift_and_noise(seed: int, offset: int) -> None:
    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.model import Candidate, Span
    from airsweeper.synth.srd import zwave_burst

    rate = 400_000
    rng = np.random.default_rng(seed)
    frame = np.pad(zwave_burst(rng, "R2"), (4000, 4000))
    noise = rng.normal(size=frame.size) + 1j * rng.normal(size=frame.size)
    spans = (Span(0, len(frame) / rate),)
    candidate = Candidate(0, -40000, 40000, 0, 20, -30, 1, spans)
    for amplitude in (0.04, 0.28):
        iq = (
            frame * np.exp(2j * np.pi * offset * np.arange(frame.size) / rate) + amplitude * noise
        ).astype(np.complex64)
        channel = Channel(candidate, rate, iq, spans, 2 * amplitude**2)
        hits = [
            hit
            for hit in srd.ShortRange().examine(channel, Context(0, rate, channel.seconds))
            if hit.type == "zwave"
        ]
        if offset > 40000:
            assert not hits
        else:
            (hit,) = hits
            assert hit.certainty == Certainty.DECODED
            assert hit.facts["frames"] == 2


def test_r2_timing_votes_are_not_extra_frames() -> None:
    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.model import Candidate, Span
    from airsweeper.synth.srd import zwave_burst

    rng = np.random.default_rng(19)
    rate = 400_000

    def read(iq: IQ) -> list:
        spans = (Span(0, len(iq) / rate),)
        candidate = Candidate(0, -40000, 40000, 0, 20, -30, 1, spans)
        channel = Channel(candidate, rate, iq, spans, 0.001)
        return [
            e
            for e in srd.ShortRange().examine(channel, Context(0, rate, channel.seconds))
            if e.type == "zwave"
        ]

    wave = zwave_burst(rng, "R2")
    single = np.pad(wave[: -round(0.0052 * rate)], (1000, 1000))
    (hit,) = read(single)
    assert hit.certainty == Certainty.MEASURED and hit.facts["frames"] == 1
    bad = np.pad(zwave_burst(rng, "R2", bad_check=True), (1000, 1000))
    assert not any(e.certainty == Certainty.DECODED for e in read(bad))
    assert not read(rng.permutation(wave))
    noise = (rng.normal(size=wave.size) + 1j * rng.normal(size=wave.size)).astype(np.complex64)
    assert not read(noise)
    (mixed,) = read(np.concatenate([wave, bad]))
    assert mixed.certainty == Certainty.DECODED and mixed.facts["frames"] == 2


def test_r2_fractional_samples() -> None:
    from scipy import signal

    from airsweeper.channel import Channel
    from airsweeper.model import Candidate, Span
    from airsweeper.synth.srd import zwave_burst

    rate = 250000
    rng = np.random.default_rng(10)
    wave = signal.resample_poly(np.pad(zwave_burst(rng, "R2"), (4000, 4000)), 5, 8)
    noise = rng.normal(size=wave.size) + 1j * rng.normal(size=wave.size)
    iq = (wave * np.exp(2j * np.pi * 8100 * np.arange(wave.size) / rate) + 0.45 * noise).astype(
        "c8"
    )
    spans = (Span(0, len(iq) / rate),)
    channel = Channel(
        Candidate(0, -60000, 60000, 0, 20, -30, 1, spans), rate, iq, spans, 2 * 0.45**2
    )
    assert sum(srd._r2_retry(b, rate) is not None for b in srd._bursts(channel)) == 2
