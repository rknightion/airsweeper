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


def test_progress_uses_parent_counts_and_worker_clocks(receiver):
    from airsweeper.harvest.metrics import consume

    def points(name):
        return [
            point
            for metric in signals(receiver)[2]
            if metric.name == "radio.job." + name
            for point in metric.gauge.data_points
        ]

    telemetry.init("radio-harvest")
    before = time.time()
    consume(
        {
            "state": "paused",
            "done": 3,
            "open": 2,
            "waiting": 4,
            "last_error": "private-input",
            "workers": [
                {"slot": 1, "idle_seconds": 12},
                {"slot": 64, "idle_seconds": 3},
                {"slot": 65, "idle_seconds": 42},
            ],
        }
    )
    after = time.time()
    deadline = time.monotonic() + 5
    while not points("files.open") and time.monotonic() < deadline:
        time.sleep(0.02)
    assert points("files.open")[-1].as_int == 2
    assert points("files.done")[-1].as_int == 3
    assert points("files.waiting")[-1].as_int == 6
    assert points("paused")[-1].as_int == 1
    progress = {
        attr.value.int_value: point.as_double
        for point in points("worker.last_progress")
        for attr in point.attributes
        if attr.key == "radio.slot"
    }
    assert set(progress) == {1, 64}
    assert before - 12 <= progress[1] <= after - 12
    assert before - 3 <= progress[64] <= after - 3
    consume({"state": "complete", "done": 9, "open": 0, "waiting": 0, "workers": []})
    telemetry.shutdown()
    assert points("paused")[-1].as_int == 0
    assert points("files.done")[-1].as_int == 9
    assert points("files.open")[-1].as_int == points("files.waiting")[-1].as_int == 0
    assert _ages(receiver)[-1] == 0
    assert [p.as_double for p in points("worker.last_progress")[-2:]] == [0, 0]
    assert all(b"private-input" not in body for _, body in receiver)
