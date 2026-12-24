"""Only ages and the bounded process labels appear on the wire."""

import time

import pytest

from airsweeper import telemetry
from tests.test_telemetry import signals

pytest_plugins = ("tests.test_telemetry",)


def _ages(seen):
    return [
        point.as_double
        for metric in signals(seen)[2]
        if metric.name == "radio.job.queue.oldest"
        for point in metric.gauge.data_points
    ]


@pytest.mark.parametrize("role", ["main", "backfill"])
def test_unfinished_files_age_until_last_completion(receiver, role):
    telemetry.init("radio-harvest", role)
    telemetry.update(files_waiting=3)
    time.sleep(0.15)
    telemetry.update(files_waiting=1)
    deadline = time.monotonic() + 5
    while not _ages(receiver) and time.monotonic() < deadline:
        time.sleep(0.02)
    telemetry.update(files_waiting=0)
    telemetry.shutdown()
    ages = _ages(receiver)
    assert max(ages) >= 0.15
    assert ages[-1] == 0


def test_queue_clock_and_failure_cleanup(receiver):
    telemetry.init("radio-sync")
    with pytest.raises(ValueError, match="private-input"), telemetry.queued():
        telemetry.oldest(time.time() - 80)
        deadline = time.monotonic() + 5
        while not _ages(receiver) and time.monotonic() < deadline:
            time.sleep(0.02)
        raise ValueError("private-input")
    telemetry.shutdown()
    assert 80 <= max(_ages(receiver)) < 90
    assert _ages(receiver)[-1] == 0
    assert all(b"private-input" not in body for _, body in receiver)


@pytest.mark.parametrize("count", [1, 2])
def test_harvest_reports_queue_before_any_worker_finishes(receiver, tmp_path, monkeypatch, count):
    from concurrent import futures

    from airsweeper import harvest
    from tests.helpers import CENTRE, record

    for i in range(count):
        _, reader = record(tmp_path, [], seconds=0.1, name=f"scene{i}")
        reader.close()

    pending = []

    def stall(pool, scan, work, token):
        future = futures.Future()
        pending.append(future)
        if len(pending) == count:
            deadline = time.monotonic() + 5
            while not signals(receiver)[2] and time.monotonic() < deadline:
                time.sleep(0.02)
            assert any(age > 0 for age in _ages(receiver))
            assert any(
                point.as_int == count
                for metric in signals(receiver)[2]
                if metric.name == "radio.job.files.waiting"
                for point in metric.gauge.data_points
            )
            for item in pending:
                item.set_result(({}, {}, 0.1, None))
        return future

    monkeypatch.setattr(futures.ProcessPoolExecutor, "submit", stall)
    assert harvest.run(tmp_path, [tmp_path], [f"{CENTRE}:15000:pocsag"], count, 0, False, False)
    assert len(pending) == count
    assert _ages(receiver)[-1] == 0


def test_harvest_drains_queue_when_no_file_reaches_a_worker(receiver, tmp_path):
    from airsweeper import harvest
    from tests.helpers import CENTRE, RATE, record

    _, reader = record(tmp_path, [], seconds=0.1)
    reader.close()
    (tmp_path / "invalid.sigmf-meta").write_text("{}")
    outside = f"{CENTRE + RATE}:15000:pocsag"
    assert not harvest.run(tmp_path, [tmp_path], [outside], 1, 0, False, False)
    assert _ages(receiver)[-1] == 0
