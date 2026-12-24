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
