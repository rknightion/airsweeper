"""Generated recordings and real spawned processes, including blocked input and exit."""

import os
import sqlite3
import struct
import threading
from contextlib import closing
from multiprocessing.connection import Connection

import pytest

from airsweeper import harvest
from airsweeper.cli import main
from tests.helpers import record


@pytest.fixture
def scene(tmp_path):
    meta, reader = record(tmp_path, [], seconds=0.3, centre_hz=200000000, rate_hz=200000)
    reader.close()
    args = [
        "harvest",
        "--data",
        str(tmp_path),
        "--channel",
        "200031000:15000:pocsag",
        str(tmp_path),
    ]
    return args, tmp_path / meta.file


def test_stalled_recording_is_reclaimed(scene, tmp_path, capsys):
    args, data = scene
    saved = data.rename(tmp_path / "saved")
    os.mkfifo(data)
    assert main([*args, "--worker-timeout", "2"]) == 1
    assert "timed out" in capsys.readouterr().err
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select result from runs").fetchall() == [("failed",)]
        assert not db.execute("select 1 from harvest").fetchone()
        saved.replace(data)
        assert main(args) == 0
        assert main(args) == 0
        assert db.execute("select attempts,state from work").fetchall() == [(2, "done")]


def _crash(work, token):
    os._exit(3)


def _partial_result(work, token):
    # Die after the result length prefix and one byte, leaving recv() mid-frame.
    # Only the spawned child's own result pipe is changed.
    def interrupted(self, buf, offset=0, size=None):
        os.write(self.fileno(), struct.pack("!i", 2048) + b"x")
        os._exit(8)

    Connection.send_bytes = interrupted


def test_abrupt_worker_loss_is_reported(scene, monkeypatch, capsys):
    args, _ = scene
    with monkeypatch.context() as m:
        m.setattr(harvest, "scan", _crash)
        assert main(args) == 1
    assert "exited unexpectedly" in capsys.readouterr().err
    assert main(args) == 0


def test_truncated_worker_reply_cannot_block_shutdown(scene, monkeypatch, capsys):
    args, _ = scene
    monkeypatch.setattr(harvest, "scan", _partial_result)
    assert main([*args, "--worker-timeout", "4"]) == 1
    assert "retry unfinished recordings" in capsys.readouterr().err


def _stall_at_exit(work, token):
    threading.Thread(target=threading.Event().wait, args=(25,), daemon=False).start()
    from airsweeper.harvest.decode import scan

    return scan(work, token)


def test_worker_that_cannot_exit_fails_run(scene, tmp_path, monkeypatch, capsys):
    args, _ = scene
    monkeypatch.setattr(harvest, "scan", _stall_at_exit)
    monkeypatch.setattr(harvest, "EXIT_TIMEOUT", 1)
    assert main(args) == 1
    assert "during exit" in capsys.readouterr().err
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select result from runs").fetchall() == [("failed",)]


def _vary_speed(work, token):
    from unittest.mock import patch

    from airsweeper.harvest import decode

    source = decode.source

    def paced(*args, **kwargs):
        if work.path.stem == "silent":
            threading.Event().wait(12)
        for frame in source(*args, **kwargs):
            if work.path.stem != "silent":
                threading.Event().wait(1)
            yield frame

    with patch.object(decode, "source", paced):
        return decode.scan(work, token)


def test_only_worker_without_progress_needs_retry(scene, tmp_path, monkeypatch, capsys):
    args, _ = scene
    _, reader = record(
        tmp_path, [], seconds=0.3, centre_hz=200000000, rate_hz=200000, name="silent"
    )
    reader.close()
    for n in range(7):
        args.extend(["--channel", f"{199930000 + n * 10000}:8000:pocsag"])
    args.extend(["--jobs", "2", "--worker-timeout", "40"])
    with monkeypatch.context() as m:
        m.setattr(harvest, "scan", _vary_speed)
        m.setattr(harvest, "IDLE_TIMEOUT", 6, raising=False)
        assert main(args) == 1
    assert "without progress" in capsys.readouterr().err
    assert main(args) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute(
            "select path like '%silent.sigmf-meta', attempts,state,count(*) from work group by 1,2,3 order by 1"
        ).fetchall() == [(0, 1, "done", 8), (1, 2, "done", 8)]


def test_paused_time_is_excluded(tmp_path, monkeypatch):
    import json

    from airsweeper.harvest import progress

    clock = tmp_path / "clock.json"
    monkeypatch.setenv("AIRSWEEPER_RUN_CLOCK", str(clock))
    with monkeypatch.context() as m:
        m.setattr(progress.time, "monotonic", lambda: 2000.0)
        progress.write(clock, {"offset": 2, "frozen": 100})
        assert progress.now() == 98
        progress.write(clock, {"offset": 1902})
        assert progress.now() == 98
        progress.publish(tmp_path, 10, 4, 5, [(3, [95, 12])], 60)
        got = json.loads((tmp_path / "progress.json").read_text())
        assert got["workers"] == [{"slot": 3, "idle_seconds": 3, "windows": 12}]
        assert got["open"] + got["waiting"] + got["done"] == 10


def test_recording_plans_have_distinct_readers(scene, tmp_path):
    _, reader = record(tmp_path, [], seconds=0.3, centre_hz=200000000, rate_hz=200000, name="other")
    reader.close()
    plans = {
        p: ["200031000:15000:" + ("pocsag" if p.stem == "scene" else "observe")]
        for p in tmp_path.glob("*.sigmf-meta")
    }
    assert harvest.run(
        tmp_path, list(plans), [], 2, 0, False, False, retain=True, checkpoint=True, plans=plans
    )
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute(
            "select decoder,count(*) from work group by decoder order by decoder"
        ).fetchall() == [("observe", 1), ("pocsag", 1)]
    assert not list((tmp_path / ".unfinished").iterdir())


def test_paused_unit_must_thaw_before_stop(tmp_path, monkeypatch):
    from airsweeper.harvest import progress, service

    operations = []
    progress.write(tmp_path / "progress.json", {"total": 3, "done": 0, "open": 1, "waiting": 2})

    def manager(action, *args, **kwargs):
        if action == "show":
            return "ActiveState=active\nFreezerState=frozen\n"
        if action == "stop" and not operations:
            raise OSError("unit is frozen")
        operations.append(action)

    monkeypatch.setattr(service, "system", manager)
    result = service.control(tmp_path, "proof.service", "stop", [], {})
    assert result["state"] == "stopped"
    assert result["waiting"] == 3 and result["open"] == 0
    assert operations == ["thaw", "stop"]


def test_resume_requires_pinned_reader(tmp_path, monkeypatch):
    from airsweeper.harvest import service

    monkeypatch.setattr(
        service, "system", lambda *args: "ActiveState=inactive\nFreezerState=running\n"
    )
    monkeypatch.setattr(service.subprocess, "run", lambda *args, **kwargs: None)
    settings = {"workers": 1}
    command = ["reader"]
    service.control(tmp_path, "proof.service", "start", command, settings)
    with pytest.raises(ValueError, match="changed"):
        service.control(tmp_path, "proof.service", "resume", command, {"workers": 2})
    assert (
        service.control(tmp_path, "proof.service", "resume", command, settings)["state"]
        == "running"
    )


def test_resume_rate_ignores_previously_completed_files(tmp_path, monkeypatch):
    from airsweeper.harvest import progress

    monkeypatch.setattr(progress, "now", lambda: 40)
    resumed = progress.publish(tmp_path, 90, 80, 10, [], 20, unchanged=79)
    assert resumed["recordings_per_second"] == 0.05
    assert resumed["remaining_seconds"] == 200
