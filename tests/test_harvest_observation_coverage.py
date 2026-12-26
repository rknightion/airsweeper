"""A checked packet saves measurement work without hiding other bursts."""

import pytest

from airsweeper import channel, listen_sensors
from airsweeper.harvest import decode, parse
from airsweeper.synth.scene import Placement
from tests.helpers import record, tone


@pytest.mark.parametrize(
    ("burst_times", "time_window", "survivors"),
    [
        pytest.param((0.15,), {}, [], id="covered"),
        pytest.param((0.15, 0.55, 0.8), {}, [0.55, 0.8], id="uncovered"),
        pytest.param((0.15,), {"time_window_s": 1.0}, [0.15], id="search-window"),
    ],
)
def test_measure_only_windows_with_uncovered_observations(
    tmp_path, monkeypatch, burst_times, time_window, survivors
):
    centre, rate = 200_000_000, 200_000
    meta, source = record(
        tmp_path,
        [Placement(tone(), centre, 38, start_s=t, seconds=0.08) for t in burst_times],
        seconds=1,
        centre_hz=centre,
        rate_hz=rate,
    )
    source.close()
    report = {"model": "Synthetic", "duration_s": 0.08, **time_window}

    def read(*_):
        yield 0.15, "CRC", report

    measure = channel.measure
    measurements = []

    def counted(cut):
        measurements.append(cut.times[0].start)
        return measure(cut)

    # The only substitute for the decoder is its external input boundary.
    monkeypatch.setattr(listen_sensors, "external", read)
    monkeypatch.setattr(channel, "measure", counted)
    requests = parse([f"{centre}:15000:packet-sensor-rtl433"])
    path = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    work = decode.Work(path, meta, requests, 0, False, tmp_path, True)
    rows, errors, _, _ = decode.scan(work, None)
    assert not errors
    result = rows[requests[0], 0]
    assert [
        (row["sample_offset"], row["check"], row["decoded"])
        for kind, row in result.output
        if kind == "messages"
    ] == [(round(0.15 * rate), "CRC", report)]
    assert [
        row["sample_offset"] / rate
        for kind, row in result.output
        if kind == "observations" and row["mode"] == "unknown"
    ] == pytest.approx(survivors, abs=0.01)
    assert measurements == ([0.0] if survivors else []), "measured a window with no stored burst"
