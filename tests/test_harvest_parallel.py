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


@pytest.mark.parametrize("width", [1, 2])
def test_sensor_gate_preserves_shared_observer_and_audit(monkeypatch, bank, width):
    calls = []

    def empty(iq, rate, model):
        calls.append(rate)
        return ()

    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", str(width))
    monkeypatch.setattr(listen_sensors, "external", empty)
    first, second = bank.requests
    observer = parse([f"{first.tuning.centre}:60000:observe"])[0]
    shared = replace(bank, requests=(first, second, observer))
    before, errors, *_ = decode.scan(shared, None)
    assert not errors and len(calls) == 2
    assert before[observer, 0].output
    calls.clear()
    gated = replace(shared, gate_sensors=True)
    after, errors, *_ = decode.scan(gated, None)
    assert not errors and not calls
    assert after[observer, 0] == before[observer, 0]
    assert all(after[r, 0].attempts[0][-1] == "skipped" for r in (first, second))
    audited, errors, *_ = decode.scan(replace(gated, audit=100), None)
    assert not errors and len(calls) == 2
    assert all(audited[r, 0].visits == 1 for r in (first, second))


@pytest.mark.parametrize("width", [1, 2])
def test_sensor_gate_keeps_a_short_peak(monkeypatch, bank, width):
    def packet(iq, rate, model):
        yield 0.01, "CRC", {"value": 123}

    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", str(width))
    monkeypatch.setattr(listen_sensors, "external", packet)
    iq = np.random.default_rng(12).standard_normal(96_000).astype(np.complex64)
    iq[12000:13200] += 8 * np.exp(2j * np.pi * 100_000 * np.arange(1200) / 480_000)
    meta = write_scene(bank.folder, "peak", iq, 200_000_000, 480_000)
    work = replace(bank, meta=meta, path=bank.folder / "peak.sigmf-meta", gate_sensors=True)
    rows, errors, *_ = decode.scan(work, None)
    assert not errors
    first, second = work.requests
    assert rows[first, 0].visits == 0
    assert rows[second, 0].frames == 1


def test_sensor_gate_policy_only_reclaims_its_own_requests(bank):
    from airsweeper.harvest import store

    observer = parse([f"{bank.requests[0].tuning.centre}:60000:observe"])[0]
    requests = (*bank.requests, observer)
    with store.connect(bank.folder, {}) as (db, _):

        def claim(gate):
            return store.claim(
                db,
                bank.path,
                requests,
                0,
                False,
                False,
                bank.folder,
                True,
                False,
                gate_sensors=gate,
            )

        work = claim(True)
        assert work.gate_sensors and work.requests == requests
        with db:
            db.execute("update work set state='done'")
        assert claim(True) is None
        full = claim(False)
        assert not full.gate_sensors and full.requests == bank.requests


@pytest.mark.parametrize("width", [1, 2])
def test_weak_short_sensor_burst_keeps_its_window(tmp_path, monkeypatch, width):
    from airsweeper.synth.scene import resample
    from airsweeper.synth.srd import x3d_burst

    # One short packet surrounded by noise. Its mean is close to the floor.
    rng = np.random.default_rng(342)
    iq = rng.standard_normal((800_000, 2), np.float32).view(np.complex64).ravel()
    burst = resample(x3d_burst(rng, (1,)), 800_000, 2_000_000)
    iq[200_000 : 200_000 + len(burst)] += 1.1 * burst
    meta = write_scene(tmp_path, "weak", iq, 200_000_000, 2_000_000)
    path = tmp_path / "weak.sigmf-meta"
    requests = parse(
        [f"{centre}:500000:packet-sensor-rtl433" for centre in (200_000_000, 200_600_000)]
    )
    first, neighbour = requests
    work = decode.Work(path, meta, requests, 0, False, tmp_path, True, gate_sensors=True)

    def packet(iq, rate, model):
        yield 0.1, "CRC", {"value": 123}

    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", str(width))
    monkeypatch.setattr(listen_sensors, "external", packet)
    rows, errors, *_ = decode.scan(work, None)
    assert not errors
    assert 3 < rows[first, 0].peak_db < 4
    assert rows[first, 0].frames == 1
    assert rows[neighbour, 0].visits == 0


def test_sensor_gate_reads_short_cuts_without_an_idle_reference(bank, monkeypatch):
    iq = (
        np.random.default_rng(31)
        .standard_normal((45_600, 2), np.float32)
        .view(np.complex64)
        .ravel()
    )
    meta = write_scene(bank.folder, "short", iq, 200_000_000, 480_000)
    work = replace(bank, meta=meta, path=bank.folder / "short.sigmf-meta", gate_sensors=True)
    monkeypatch.setattr(listen_sensors, "external", lambda *args: ())
    rows, errors, *_ = decode.scan(work, None)
    assert not errors
    assert all(r.peak_db < 3 and r.visits == 1 for r in rows.values())
