"""Several independent sensor channels from the same synthetic recording."""

from dataclasses import replace
from threading import Barrier

import numpy as np
import pytest

from airsweeper import listen_sensors
from airsweeper.harvest import decode, parse
from airsweeper.synth.scene import write_scene


@pytest.fixture
def bank(tmp_path):
    centre = 200_000_000
    iq = np.random.default_rng(7).standard_normal(96_000).astype(np.complex64)
    meta = write_scene(tmp_path, "bank", iq, centre, 480_000)
    plan = parse([f"{centre + i}:60000:packet-sensor-rtl433" for i in (-100_000, 100_000)])
    return decode.Work(tmp_path / "bank.sigmf-meta", meta, plan, 0, False, tmp_path, True)


def test_sensor_workers_share_a_bank_and_resume_serially(monkeypatch, bank):
    def packet(iq, rate, model):
        yield 0.01, "CRC", {"value": int(abs(iq[0]) * 1000)}

    monkeypatch.setattr(listen_sensors, "external", packet)
    baseline = decode.scan(bank, None)
    assert not baseline[1]
    assert [row.frames for row in baseline[0].values()] == [1, 1]
    together = Barrier(2, timeout=3)

    def concurrent(iq, rate, model):
        together.wait()
        yield from packet(iq, rate, model)

    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", "2")
    monkeypatch.setattr(listen_sensors, "external", concurrent)
    work = replace(bank, checkpoint=True)
    parallel = decode.scan(work, None)
    assert not parallel[1]
    assert parallel == baseline
    monkeypatch.delenv("AIRSWEEPER_SENSOR_WORKERS")
    monkeypatch.setattr(listen_sensors, "external", lambda *_: pytest.fail("lost checkpoint"))
    assert decode.scan(work, None) == baseline


def test_protected_channel_never_reaches_a_sensor_worker(monkeypatch, bank):
    first, second = bank.requests
    submitted = []

    def packet(iq, rate, model):
        submitted.append(rate)
        yield 0.01, "CRC", {"value": 123}

    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", "2")
    monkeypatch.setattr(listen_sensors, "external", packet)
    protected = ((first.tuning.centre, first.tuning.width, 0, 1000),)
    rows, errors, _, _ = decode.scan(replace(bank, protected=protected), None)
    assert not errors
    assert len(submitted) == 1
    assert not rows[first, 0].output
    assert rows[second, 0].output[0][1]["decoded"] == {"value": 123}


def test_failed_sensor_can_resume_without_rereading_its_neighbour(monkeypatch, bank):
    together = Barrier(2, timeout=3)

    def packet(iq, rate, model):
        if together.wait() == 0:
            raise OSError
        yield 0.01, "CRC", {"value": 321}

    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", "2")
    monkeypatch.setattr(listen_sensors, "external", packet)
    work = replace(bank, checkpoint=True)
    rows, errors, _, _ = decode.scan(work, None)
    assert list(errors.values()) == ["OSError"]
    failed = next(iter(errors))
    assert (failed, 0) not in rows
    assert len(rows) == 1

    def retry(iq, rate, model):
        yield 0.02, "CRC", {"value": 456}

    monkeypatch.setattr(listen_sensors, "external", retry)
    recovered, errors, _, _ = decode.scan(work, None)
    assert not errors
    assert recovered[failed, 0].output[0][1]["decoded"] == {"value": 456}
    for key, row in rows.items():
        assert recovered[key] == row


def test_new_broadcast_restriction_applies_to_following_tunings(tmp_path, monkeypatch):
    from airsweeper.synth import generators
    from airsweeper.synth.scene import Placement
    from tests.helpers import record

    centre = 200_000_000
    meta, reader = record(
        tmp_path,
        [Placement(generators()["wfm"], centre, 28)],
        seconds=1.25,
        centre_hz=centre,
        rate_hz=500_000,
    )
    reader.close()
    plan = parse(
        [
            f"{centre}:180000:broadcast-fm",
            f"{centre + 10000}:15000:packet-sensor-rtl433",
            f"{centre + 30000}:15000:packet-sensor-rtl433",
        ]
    )
    submitted = []

    def packet(iq, rate, model):
        submitted.append(rate)
        return []

    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", "2")
    monkeypatch.setattr(listen_sensors, "external", packet)
    path = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    work = decode.Work(path, meta, plan, 0, False, tmp_path, True, checkpoint=True)
    rows, errors, _, _ = decode.scan(work, None)
    assert not errors
    assert rows[plan[0], 0].output[0][1]["metadata_only"]
    assert not submitted
