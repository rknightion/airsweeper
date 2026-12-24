"""One unreadable call must not block later work or replace newer results."""

import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import replace

import numpy as np
import pytest

from airsweeper import cli, listen_store
from airsweeper import listen_transcribe as reader


@pytest.fixture
def queue(tmp_path, monkeypatch):
    dbpath = tmp_path / "calls.db"
    config = tmp_path / "speech.toml"
    config.write_text("""[speech]
endpoint = "http://127.0.0.1:9000/transcribe"
model = "one"
version = "a"
verifier = "two"
verifier_version = "b"
""")
    rows = []
    for i in range(2):
        filename = f"{i}.mp3"
        (tmp_path / filename).write_bytes(bytes([i]))
        rows.append(
            (
                "calls",
                {
                    "mode": "test",
                    "mhz": 440,
                    "utc": f"2025-01-01T00:00:0{i}Z",
                    "file": filename,
                    "status": "audio",
                },
            )
        )
    with listen_store.run(dbpath, {}) as (db, run):
        listen_store.write(db, run, tmp_path, rows)
    monkeypatch.setattr(reader, "_pcm", lambda b: np.ones(24000))
    monkeypatch.setattr(reader, "_heard", lambda audio: True)
    return (
        dbpath,
        config,
        ["listen", "transcribe", "--database", str(dbpath), "--config", str(config)],
    )


@pytest.mark.parametrize("failure", ["timeout", "invalid_response"])
def test_bad_call_does_not_block_queue(queue, monkeypatch, capsys, failure):
    dbpath, config, args = queue
    attempts = []

    def request(endpoint, model, mp3):
        attempts.append(mp3)
        if mp3 == bytes([0]):
            if failure == "timeout":
                raise TimeoutError("private diagnostic")
            return {"private diagnostic": None}
        return {"segments": []}

    monkeypatch.setattr(reader, "_request", request)
    assert cli.main(args) == 1
    with closing(sqlite3.connect(dbpath)) as db:
        assert db.execute("select call,status from call_transcripts").fetchall() == [
            (2, "speech_not_understood")
        ]
        for _ in range(3):
            cli.main(args)
        assert attempts == [bytes([0]), bytes([1]), bytes([0]), bytes([0])]
        assert db.execute("select call,attempts,reason from transcript_failures").fetchall() == [
            (1, 3, failure)
        ]
        config.write_text(config.read_text().replace('"a"', '"new"'))
        monkeypatch.setattr(reader, "_request", lambda *a: {"segments": []})
        assert cli.main(args) == 0
        assert db.execute("select count(*) from transcript_failures").fetchone() == (0,)
    out, err = capsys.readouterr()
    assert "private diagnostic" not in out + err


def test_superseded_watcher_does_not_decode(queue, monkeypatch):
    dbpath, _, _ = queue
    old = reader.Settings("http://127.0.0.1:9000/transcribe", "one", "a", "two", "b")
    with listen_store.run(dbpath, {}, "transcribe") as (db, older):
        monkeypatch.setattr(reader, "_request", lambda *a: {"segments": []})
        with listen_store.run(dbpath, {}, "transcribe") as (other, newer):
            reader._process(other, newer, replace(old, version="new"), None, Counter())
        monkeypatch.setattr(
            reader, "_request", lambda *a: pytest.fail("older watcher decoded a newer result")
        )
        reader._process(db, older, old, None, Counter())
        assert (
            db.execute("select count(*) from call_transcripts where run=?", (newer,)).fetchone()[0]
            == 2
        )


@pytest.mark.parametrize(
    "status,body,fatal",
    [
        (500, b'{"error":"private audio"}', False),
        (404, b"", True),
        (400, b'{"error":{"code":"model_not_found"}}', True),
    ],
)
def test_http_errors_distinguish_bad_calls_from_missing_models(
    queue, monkeypatch, status, body, fatal
):
    dbpath, _, args = queue
    replies = []

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args):
            pass

        def close(self):
            pass

        def getresponse(self):
            self.status = status if not replies else 200
            replies.append(self.status)
            return self

        def read(self, *args):
            return body if self.status != 200 else b'{"segments":[]}'

    monkeypatch.setattr(reader, "HTTPConnection", Connection)
    assert cli.main(args) == 1
    with closing(sqlite3.connect(dbpath)) as db:
        errors = db.execute("select call,reason from transcript_failures").fetchall()
        assert errors == ([] if fatal else [(1, "http_500")])
        assert replies == ([status] if fatal else [status, 200])


def test_replaced_audio_and_explicit_retry(queue, monkeypatch):
    dbpath, _, args = queue

    def timeout(*args):
        raise TimeoutError

    monkeypatch.setattr(reader, "_request", timeout)
    for _ in range(3):
        assert cli.main(args) == 1
    with closing(sqlite3.connect(dbpath)) as db:
        db.execute("update calls set seconds=19 where id=1")
        db.commit()
        assert db.execute("select call from transcript_failures").fetchall() == [(2,)]
        monkeypatch.setattr(reader, "_request", lambda *a: {"segments": []})
        assert cli.main(args) == 0
        assert db.execute("select call from call_transcripts").fetchall() == [(1,)]
        assert cli.main([*args, "--call", "2"]) == 0
        assert db.execute("select count(*) from transcript_failures").fetchone() == (0,)
