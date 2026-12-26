"""Exact checked sensor reports across neighbouring harvest cuts."""

from dataclasses import replace

import numpy as np

from airsweeper import listen_sensors
from airsweeper.harvest import decode, events, parse, store
from airsweeper.synth import scene


def test_checked_sensor_overlap(tmp_path, monkeypatch):
    centre, rate = 200_000_000, 480_000
    iq = scene.mix([], centre, rate, 5, np.random.default_rng(73))
    meta = scene.write_scene(tmp_path, "sensor-overlap", iq, centre, rate)
    requests = parse([f"{centre + step}:120000:packet-sensor-rtl433" for step in (-95_000, 95_000)])
    path = tmp_path / "sensor-overlap.sigmf-meta"
    work = decode.Work(
        path,
        meta,
        requests,
        0,
        False,
        tmp_path,
        True,
        cache_types=("packet-sensor-rtl433",),
        cache_limit=32_000_000,
    )
    # Keep the bank, packet event conversion and replay real. Substitute only
    # the external receiver, which can independently find a report in either cut.
    a = {"model": "Synthetic", "id": 17, "detail": {"value": 1, "scale": 2}}
    a_reordered = {"detail": {"scale": 2, "value": 1}, "id": 17, "model": "Synthetic"}
    b = {**a, "detail": {"value": 2, "scale": 2}}
    c = {**a, "id": 18}
    early, seam, edge = 3.625, 3.75, 4.0
    sample = 1 / rate

    def read(samples, channel_rate, model):
        if len(samples) == 4 * channel_rate:
            raw = [(early, a), (seam, a), (seam, a), (seam, c), (edge, a)]
        else:
            assert len(samples) == 1.5 * channel_rate
            raw = [
                (seam - 3.5, a_reordered),
                (seam - 3.5, b),
                (seam - 3.5, c),
                (seam - 3.5, c),
                (seam - 3.5 + sample, a),
                (edge - 3.5, a),
            ]
        yield from ((delay, "CRC", fields) for delay, fields in raw)

    def scan(selected):
        rows, errors, _, _ = decode.scan(selected, None)
        assert not errors
        return rows

    monkeypatch.setattr(listen_sensors, "external", read)
    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", "1")
    direct = scan(work)
    expected = [
        (early, a),
        (seam, a),
        (seam, a),
        (seam, c),
        (edge, a),
        (seam, b),
        (seam, c),
        (seam + sample, a),
        (edge, a),
    ]
    for request in requests:
        result = direct[request, 0]
        assert result.frames == len(expected), "overlap inflated checked sensor frames"
        assert [
            (
                item["frequency_hz"],
                item["sample_offset"],
                item["mode"],
                item["check"],
                item["decoded"],
            )
            for kind, item in result.output
            if kind == "messages" and item["passed"]
        ] == [
            (request.tuning.centre, round(at * rate), "sensor-rtl433", "CRC", fields)
            for at, fields in expected
        ]
        assert result.visits == 2
        assert [(first, stop, state) for first, stop, _, state in result.attempts] == [
            (0, 4 * rate, "found"),
            (round(3.5 * rate), 5 * rate, "found"),
        ]

    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", "2")
    pooled = replace(work, checkpoint=True)
    assert scan(pooled) == direct
    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", "1")
    with monkeypatch.context() as restart:

        def unexpected(*args):
            raise AssertionError("a completed sensor batch was read again")

        restart.setattr(listen_sensors, "external", unexpected)
        assert scan(pooled) == direct

    cuts = tuple(cut for result in direct.values() for cut in result.cuts)
    assert len(cuts) == 4 and all(cut.get("sigmf") for cut in cuts)
    replay = scan(replace(work, saved=cuts))
    for key, result in direct.items():
        assert replay[key].output == result.output
        assert replay[key].frames == result.frames
        assert replay[key].attempts == result.attempts

    summary_folder = tmp_path / "summary"
    with store.connect(summary_folder, {}) as (db, run):
        summary_work = store.claim(
            db, path, requests, 0, False, False, summary_folder, False, False
        )
        assert summary_work is not None
        result = decode.scan(summary_work, None)
        summary, errors, *_ = result
        assert not errors
        for key, row in summary.items():
            assert row.frames == direct[key].frames
            assert row.visits == direct[key].visits
            assert row.certainty == direct[key].certainty
            assert not row.output and not row.cuts
        store.finish(db, run, summary_work, *result)
        rows = db.execute("select frames from harvest order by hz")
        assert [tuple(row) for row in rows] == [(9,), (9,)]
        assert not db.execute("select 1 from messages").fetchall()


def test_sensor_overlap_without_payload(tmp_path, monkeypatch):
    centre, rate = 200_000_000, 480_000
    iq = scene.mix([], centre, rate, 5, np.random.default_rng(73))
    meta = scene.write_scene(tmp_path, "sensor-without-payload", iq, centre, rate)
    path = tmp_path / "sensor-without-payload.sigmf-meta"
    requests = parse([f"{centre}:120000:packet-sensor-rtl433"])
    work = decode.Work(path, meta, requests, 0, False, tmp_path, True)
    at = 3.75  # Within both cuts.

    def packets(meta, channel, decoder, retain, **kwargs):
        delay = at - channel.times[0].start
        empty = events.packet_events(meta, channel, decoder, retain, [(delay, "CRC", {})])
        missing = events.stamp(meta, channel, "sensor-rtl433", decoder, delay)
        missing.update(passed=True, check="CRC")
        return [("messages", missing), *empty], None

    monkeypatch.setattr(events, "packets", packets)
    for retain in (True, False):
        rows, errors, _, _ = decode.scan(replace(work, retain=retain), None)
        assert not errors, "a checked sensor report does not require a decoded payload"
        result = rows[requests[0], 0]
        assert result.frames == 4, "a sample offset alone cannot identify a duplicate"
        assert result.visits == 2
        if retain:
            assert [
                (item["window_first"], item["sample_offset"])
                for kind, item in result.output
                if kind == "messages"
            ] == [(round(first * rate), round(at * rate)) for first in (0, 0, 3.5, 3.5)]
        else:
            assert not result.output
