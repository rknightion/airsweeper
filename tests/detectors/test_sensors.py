"""Devices that rtl_433 knows. Most of this runs with a stand-in for the program, the rest only where it is installed."""

from __future__ import annotations

import json
from pathlib import Path
from shutil import which
from typing import Any

import numpy as np
import pytest

from airsweeper import candidates
from airsweeper.detectors.base import Context, SliceSubject, ToolError
from airsweeper.detectors.sensors import GROUPS, Sensors, table
from airsweeper.model import Certainty, Evidence
from airsweeper.survey import make_survey
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.scene import Placement
from airsweeper.taxonomy import load
from airsweeper.trial import one
from tests import harness
from tests.helpers import CENTRE, RATE, record

MINE = ["sensors"]
AUDIO = 48_000
real = pytest.mark.skipif(which("rtl_433") is None, reason="rtl_433 is not installed")


def _fm_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(speech(rng, round(seconds * AUDIO), AUDIO) * 2500, AUDIO)


def _am_voice(rng: np.random.Generator, seconds: float) -> IQ:
    return (0.7 + 0.5 * speech(rng, round(seconds * AUDIO), AUDIO)).astype(np.complex64)


def _carrier(_: np.random.Generator, seconds: float) -> IQ:
    return np.ones(round(seconds * AUDIO), np.complex64)


def _bursts(rng: np.random.Generator, seconds: float) -> IQ:
    """Noise that comes and goes, so that the detector does hand it to the program."""
    count = round(seconds * AUDIO)
    out = unit(rng.standard_normal((count, 2), np.float32).view(np.complex64)[:, 0])
    out[np.arange(count) % (AUDIO // 2) > AUDIO // 20] = 0
    return out


PLAIN = (
    Generator("fm-voice", AUDIO, 9_000, (0, 0), _fm_voice),
    Generator("am-voice", AUDIO, 6_000, (0, 0), _am_voice),
    Generator("bare-carrier", AUDIO, 1_000, (0, 0), _carrier),
    Generator("bursts", AUDIO, 40_000, (0, 0), _bursts),
)


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Runs the detector with a program that prints the given lines and ends with the given code."""

    def run(events: list[dict[str, Any]], code: int = 0) -> list[Evidence]:
        folder = tmp_path / "bin"
        folder.mkdir()
        (folder / "lines").write_text("".join(json.dumps(e) + "\n" for e in events))
        program = folder / "rtl_433"
        program.write_text(f"#!/bin/sh\ncat '{folder}/lines'\nexit {code}\n")
        program.chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
        placed = [Placement(generators()["sensor-remote"], CENTRE, 20.0)]
        _, reader = record(tmp_path, placed, 1.5, centre_hz=CENTRE + 200_000)
        survey = make_survey(reader)
        found = tuple(c for c in candidates.find(survey) if Sensors().wants(c))
        assert found
        subject = SliceSubject(survey, found, reader)
        return list(Sensors().examine(subject, Context(CENTRE + 200_000, RATE, 1.5)))

    return run


def _event(model: str, data: str, **more: object) -> dict[str, object]:
    return {"time": "@0.700000s", "model": model, "data": data, "mic": "CRC", **more}


def test_table_has_every_group() -> None:
    assert {group for group, _ in table().values()} == set(GROUPS)
    assert {bits for _, bits in table().values()} <= {0, 4, 8, 16}


@pytest.mark.parametrize(
    ("events", "certainty"),
    [
        ([_event("ERT-SCM", "01")], Certainty.MEASURED),
        ([_event("ERT-SCM", "01"), _event("ERT-SCM", "02")], Certainty.DECODED),
        ([_event("Renault", "01")], Certainty.LIKELY),
        # the same packet again proves nothing new, whatever its strength
        ([_event("Renault", "01", rssi=-3), _event("Renault", "01", rssi=-4)], Certainty.LIKELY),
        ([_event("Renault", "01"), _event("Renault", "02")], Certainty.MEASURED),
        ([_event("Renault", str(n)) for n in range(4)], Certainty.DECODED),
        ([_event("Generic-Remote", str(n)) for n in range(9)], Certainty.LIKELY),
    ],
)
def test_level_follows_the_checksum(
    stand_in: Any, events: list[dict[str, Any]], certainty: Certainty
) -> None:
    (found,) = stand_in(events)
    assert found.certainty == certainty
    assert found.facts["protocol"] == events[0]["model"]
    assert found.facts["events"] == len(events)


def test_unknown_model_is_other_and_its_name_is_no_fact(stand_in: Any) -> None:
    (found,) = stand_in([_event("Made-Up-TEST1", "01"), _event("Made-Up-TEST1", "02")])
    assert (found.type, found.certainty) == ("sensor-other", Certainty.LIKELY)
    assert "protocol" not in found.facts


def test_one_packet_without_a_known_checksum_is_nothing(stand_in: Any) -> None:
    assert stand_in([_event("Made-Up-TEST1", "01")]) == []


@pytest.mark.parametrize("model", ["Wireless-MBus", "DeltaDore-X3D", "Toyota", "Honeywell-CM921"])
def test_leaves_what_has_its_own_detector_to_that(stand_in: Any, model: str) -> None:
    assert stand_in([_event(model, "01"), _event(model, "02")]) == []


def test_failure_of_the_program_is_an_error(stand_in: Any) -> None:
    with pytest.raises(ToolError):
        stand_in([_event("ERT-SCM", "01")], code=3)


@real
@pytest.mark.parametrize(
    "type_id",
    [t.id for t in load().values() if t.family in ("srd", "lora") and not t.general],
)
def test_no_part_of_a_known_device_is_called_a_sensor(type_id: str) -> None:
    if type_id not in generators():
        pytest.skip("not generated")
    _, everything = one(type_id, 20.0)
    names = {o.named.type for o in everything if o.named.type}
    assert not {name for name in names if name.startswith("sensor-")}


@real
@pytest.mark.parametrize(
    ("group", "certainty", "protocol"),
    [
        ("weather", Certainty.DECODED, "AmbientWeather-WH31E"),
        ("tyre", Certainty.MEASURED, "Renault"),
        ("remote", Certainty.LIKELY, "Generic-Remote"),
        ("meter", Certainty.MEASURED, "ERT-SCM"),
        ("alarm", Certainty.DECODED, "Honeywell-Security"),
        ("other", Certainty.DECODED, "RadioHead-ASK"),
    ],
)
def test_real_protocol(group: str, certainty: Certainty, protocol: str) -> None:
    seen = harness.assert_named(f"sensor-{group}", certainty, detectors=MINE, rate_hz=1_200_000)
    found = harness.evidence(seen, f"sensor-{group}")
    assert found is not None
    assert found.facts["group"] == group
    assert found.facts["protocol"] == protocol
    assert not found.content  # dropped unless the user asked for it
    for marker in generators()[f"sensor-{group}"].markers:
        assert marker not in map(str, found.facts.values())


@real
def test_nothing_on_other_signals() -> None:
    names = ("lora", "wmbus", "zwave", "sigfox", "fsk-device")
    waves = [generators()[name] for name in names] + list(PLAIN)
    placed = [Placement(wave, 432_050_000 + 230_000 * n, 22.0) for n, wave in enumerate(waves)]
    seen = harness.analyse(placed, 433_000_000, 1.5, detectors=MINE)
    assert len(seen) >= len(waves)
    kept = [f.evidence for o in seen for f in o.findings if f.evidence]
    assert not [e for e in kept if e.certainty >= Certainty.MEASURED]


@real
def test_nothing_on_noise() -> None:
    seen = harness.analyse([], CENTRE, 2.0, detectors=MINE)
    assert not [f for o in seen for f in o.findings]


@real
def test_noise_between_the_pulses_does_not_hide_a_meter() -> None:
    """Its pulses last 30 us. When the level for a pulse sits in the noise, noise joins or splits them."""
    named = [
        one("sensor-meter", 20.0, seed=seed, detectors=MINE)[0] for seed in range(20_001, 20_013)
    ]
    assert [n is not None and n.named.type == "sensor-meter" for n in named] == [True] * 12


@real
@pytest.mark.parametrize("seed", [10001, 10002, 10003, 10004])
def test_weak_narrow_sensor_has_one_checked_name(seed: int) -> None:
    near, seen = one("sensor-other", 10, seed=seed, detectors=["sensors", "srd"])
    assert near and near.named.certainty >= Certainty.MEASURED
    assert [o.named.type for o in seen if o.named.type] == ["sensor-other"]


@real
def test_wide_tyre_sensor_keeps_its_specific_name() -> None:
    near, seen = one("sensor-tyre", 20, seed=20001, detectors=["sensors", "srd", "srd-split"])
    assert near and near.named.type == "sensor-tyre"
    assert not any(o.named.type == "fsk-device" for o in seen)


@real
def test_faster_alarm_keeps_its_short_pulses() -> None:
    harness.assert_named("sensor-alarm", Certainty.MEASURED, 10, seed=10002, detectors=MINE)


def test_sliding_crc_cannot_confirm_unrelated_meters(stand_in: Any) -> None:
    first = _event("Elster-PowerMeter", "01", id="100")
    other = _event("Elster-PowerMeter", "02", id="101", time="@0.800000s")
    assert not stand_in([first, first, other])
