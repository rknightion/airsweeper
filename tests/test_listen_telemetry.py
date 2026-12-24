"""The recording is the parent of both channel workers, even on failure."""

from __future__ import annotations

import os
from dataclasses import replace

import pytest

from airsweeper import cli
from airsweeper.storage import Folder
from airsweeper.synth import fourfsk, generators
from airsweeper.synth.scene import Placement
from tests.helpers import record
from tests.test_listen import _tool
from tests.test_telemetry import signals

pytest_plugins = ("tests.test_telemetry", "tests.test_listen")


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("OTEL_"):
            monkeypatch.delenv(key)


@pytest.mark.parametrize("failed", [True, False])
def test_listen_channel_workers(programs, receiver, failed):
    folder = Folder(programs)
    folder.make()
    voice = replace(generators()["dmr"], make=fourfsk.make_dmr_base)
    record(
        folder.recordings,
        [Placement(voice, 440000000, 22), Placement(voice, 440030000, 20)],
        3,
        2,
        440000000,
        120000,
    )[1].close()
    if failed:
        _tool(programs, "dsd-fme", 'print("private diagnostic")\nraise SystemExit(3)')
    result = cli.main(
        ["listen", "440", "440.03", "--data", str(programs), "--out", str(programs / "result")]
    )
    assert result == int(failed)
    logs, spans, metrics = signals(receiver)
    (recording,) = [s for s in spans if s.name == "recording"]
    workers = [s for s in spans if s.name == "worker" and s.parent_span_id == recording.span_id]
    assert len(workers) == 2
    assert {s.trace_id for s in spans} == {recording.trace_id}
    assert sum(r.body.string_value == "skip" for r in logs) == (0 if failed else 2)
    assert sum(r.body.string_value == "failure" for r in logs) == (2 if failed else 0)
    assert any(m.name == "radio.job.results" for m in metrics)
    assert any(m.name == "radio.job.reader.calls" for m in metrics)
    assert any(m.name == "radio.job.child.calls" for m in metrics)
    for _, body in receiver:
        assert b"radio.recording" not in body
        assert f"_tg{fourfsk.TALKGROUP}_src{fourfsk.SOURCE}".encode() not in body
        assert b"Group Call" not in body
        assert b"private diagnostic" not in body


def test_listen_bad_header_and_short_samples(programs, receiver):
    folder = Folder(programs)
    folder.make()
    voice = replace(generators()["dmr"], make=fourfsk.make_dmr_base)
    record(folder.recordings, [Placement(voice, 440000000, 22)], 3, 2, 440000000, 120000)[1].close()
    next(folder.recordings.glob("*.sigmf-data*")).write_bytes(b"short")
    (folder.recordings / "other.sigmf-meta").write_text("private diagnostic")
    assert cli.main(["listen", "440", "--data", str(programs), "--out", str(programs / "out")]) == 1
    logs, spans, _ = signals(receiver)
    assert sum(s.name == "recording" for s in spans) == 2
    assert sum(r.body.string_value == "failure" for r in logs) == 2
    assert all(b"private diagnostic" not in body for _, body in receiver)


def test_store_results_identical_with_telemetry(tmp_path, receiver, monkeypatch):
    import sqlite3
    from contextlib import closing

    import numpy as np

    from airsweeper.synth import srd
    from airsweeper.synth.scene import write_scene

    frame = srd.e9ca(np.random.default_rng(11))
    iq = np.pad(np.tile(frame, 2), 12000)
    write_scene(tmp_path / "recordings", "sample", iq.astype("c8"), 440000000, 240000)
    results = []
    for flag in ("true", "false"):
        monkeypatch.setenv("OTEL_SDK_DISABLED", flag)
        out = tmp_path / flag
        db = out / "listen.db"
        args = [
            "listen",
            "440",
            "--data",
            str(tmp_path),
            "--out",
            str(out),
            "--mode",
            "e9ca",
            "--save-data",
            "--database",
            str(db),
        ]
        for _ in range(2):
            assert cli.main(args) == 0
        with closing(sqlite3.connect(db)) as conn:
            results.append(
                conn.execute(
                    "SELECT utc,sample_offset,fields FROM messages ORDER BY sample_offset"
                ).fetchall()
            )
        if flag == "true":
            assert not receiver
    assert results[0] == results[1] and len(results[0]) == 2
    logs, spans, _ = signals(receiver)
    assert any(s.name == "worker" for s in spans)
    assert any(r.body.string_value == "skip" for r in logs)
    assert all(b"frame_hex" not in body and b"body_hex" not in body for _, body in receiver)
