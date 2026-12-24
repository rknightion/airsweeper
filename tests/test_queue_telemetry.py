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
