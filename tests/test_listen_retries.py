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


@pytest.fixture
def grouped():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
        CREATE TABLE conversation_members(conversation,ordinal,call INTEGER PRIMARY KEY,copy_of);
        CREATE TABLE calls(id,protocol,source,mp3,encrypted);
        CREATE TABLE call_transcripts(call,status);
        CREATE TABLE transcript_speakers(conversation,call INTEGER PRIMARY KEY,label,method);
        INSERT INTO calls VALUES(1,'nfm',NULL,'missing',0),(2,'dmr','a','b',0),(3,'nfm',NULL,'c',0);
        INSERT INTO conversation_members SELECT 'group',id,id,NULL FROM calls;
        INSERT INTO call_transcripts SELECT id,'uncertain' FROM calls;
        INSERT INTO transcript_speakers VALUES('group',1,NULL,'unknown'),('group',2,'speaker 1','radio'),
        ('group',3,NULL,'unknown');
        """)
        yield db


def test_speaker_configuration_renews_once(grouped, monkeypatch):
    monkeypatch.setattr(reader.Speakers, "_voice", lambda self, p: np.ones(1))
    for s in [
        reader.Speakers("on"),
        reader.Speakers("new"),
        reader.Speakers("new", "2"),
        reader.Speakers("new", "2", threshold=0.8),
        reader.Speakers(""),
    ]:
        assert s.update(grouped) > 0
        assert s.update(grouped) == 0
        assert grouped.execute(
            "select label,method from transcript_speakers where call=2"
        ).fetchone() == ("speaker 1", "radio")
        assert grouped.execute("select label from transcript_speakers where call=1").fetchone() == (
            "speaker 2" if s.model else None,
        )


@pytest.mark.parametrize(
    "failure,reason",
    [
        (FileNotFoundError, "missing_audio"),
        (PermissionError, "unreadable_audio"),
        (reader.EmptyAudio, "invalid_audio"),
        (TimeoutError, "timeout"),
    ],
)
def test_speaker_bad_audio_is_local(grouped, monkeypatch, failure, reason):
    grouped.execute("delete from transcript_speakers")
    grouped.commit()
    s = reader.Speakers("on")

    def voice(p):
        if p == "missing":
            raise failure("private")
        return np.ones(1)

    monkeypatch.setattr(s, "_voice", voice)
    assert s.update(grouped) == 3
    assert s.update(grouped) == 0
    assert grouped.execute(
        "select method,reason from transcript_speakers order by call"
    ).fetchall() == [("unknown", reason), ("radio", None), ("audio", None)]


def test_old_speaker_watcher_stays_idle(grouped, monkeypatch):
    monkeypatch.setattr(reader.Speakers, "_voice", lambda self, p: np.ones(1))
    reader.Speakers("new").update(grouped, 2)
    assert reader.Speakers("").update(grouped, 1) == 0
    assert grouped.execute("select method from transcript_speakers where call=1").fetchone() == (
        "audio",
    )


@pytest.mark.parametrize("cohere", [False, True])
def test_unreadable_path_does_not_block(queue, monkeypatch, cohere):
    dbpath, _, args = queue
    with closing(sqlite3.connect(dbpath)) as db:
        db.execute("update calls set mp3=? where id=1", (str(dbpath.parent),))
        db.commit()
    monkeypatch.setattr(reader, "_heard", lambda a: False)
    if cohere:
        config = reader.Cohere("python", "weights", "a", "cpu", "b")
        with listen_store.run(dbpath, {}, "transcribe") as (db, run):
            reader._process(db, run, config, None, Counter())
    else:
        assert cli.main(args) == 1
    with closing(sqlite3.connect(dbpath)) as db:
        assert db.execute("select call,reason from transcript_failures").fetchall() == [
            (1, "unreadable_audio")
        ]
        assert db.execute("select call from call_transcripts").fetchall() == [(2,)]


def test_changed_endpoint_renews_once(queue, monkeypatch):
    _, config, args = queue
    requests = []

    def request(endpoint, *a):
        requests.append(endpoint)
        return {"segments": []}

    monkeypatch.setattr(reader, "_request", request)
    assert cli.main(args) == 0
    config.write_text(config.read_text().replace("9000", "9001"))
    assert cli.main(args) == cli.main(args) == 0
    assert len(requests) == 4


def test_verifier_error_only_affects_one_call(queue, monkeypatch):
    from types import SimpleNamespace

    dbpath, _, _ = queue
    monkeypatch.setattr(reader, "_pcm", lambda b, rate=8000: np.full(rate * 2, b[0], float))
    monkeypatch.setattr(
        reader.Cohere,
        "decode",
        lambda self, x: [{"start": 0, "end": 1, "text": "one two", "confidence": 0.8}] * len(x),
    )

    def verify(self, x):
        if not x[0]:
            raise ValueError("private")
        return SimpleNamespace(text="one two")

    monkeypatch.setattr(reader.Parakeet, "_decode", verify)
    config = reader.Cohere("python", "weights", "a", "cpu", "b")
    with listen_store.run(dbpath, {}, "transcribe") as (db, run):
        reader._process(db, run, config, None, Counter())
        assert db.execute("select call from transcript_failures").fetchone()[0] == 1
        assert db.execute("select call from call_transcripts").fetchone()[0] == 2


def test_local_recognizer_rejects_one_recording(queue, monkeypatch):
    from types import SimpleNamespace

    dbpath, _, _ = queue
    monkeypatch.setattr(reader, "_pcm", lambda b, rate=8000: np.full(rate * 2, b[0], float))

    def decode(self, x):
        if not x[0]:
            raise ValueError("bad sample")
        return SimpleNamespace(text="")

    monkeypatch.setattr(reader.Parakeet, "_decode", decode)
    with listen_store.run(dbpath, {}, "transcribe") as (db, run):
        reader._process(db, run, reader.Parakeet("weights", "a"), None, Counter())
        assert db.execute("select call from transcript_failures").fetchone()[0] == 1
        assert db.execute("select call from call_transcripts").fetchone()[0] == 2


@pytest.mark.parametrize("oom", [True, False])
def test_gpu_batch_isolates_one_recording(queue, monkeypatch, oom):
    import subprocess

    dbpath, _, _ = queue
    monkeypatch.setattr(reader, "_pcm", lambda b, rate=8000: np.full(rate * 2, b[0], float))

    def decode(self, x):
        if not x[0][0]:
            if oom:
                raise BlockingIOError
            raise subprocess.TimeoutExpired("worker", 240)
        return [{"start": 0, "end": 1, "text": "one two", "confidence": 0.8}] * len(x)

    from types import SimpleNamespace

    stamps = []
    monkeypatch.setattr(reader.telemetry, "enabled", lambda: True)
    monkeypatch.setattr(reader.telemetry, "oldest", stamps.append)
    monkeypatch.setattr(reader.Cohere, "decode", decode)
    monkeypatch.setattr(reader.Parakeet, "_decode", lambda *a: SimpleNamespace(text="one two"))
    with listen_store.run(dbpath, {}, "transcribe") as (db, run):
        counts = Counter()
        reader._process(db, run, reader.Cohere("python", "weights", "a", "cpu", "b"), None, counts)
        assert counts["deferred"] == int(oom)
        assert stamps[0] is not None and stamps[-1] == stamps[0]
        assert [tuple(r) for r in db.execute("select call,reason from transcript_failures")] == (
            [] if oom else [(1, "timeout")]
        )
        assert db.execute("select call from call_transcripts").fetchone()[0] == 2


def test_age_uses_the_oldest_eligible_producer(queue, monkeypatch):
    dbpath, config, args = queue
    with closing(sqlite3.connect(dbpath)) as db, db:
        db.execute("UPDATE runs SET ended=datetime(1000000000, 'unixepoch')")
    stamps = []
    monkeypatch.setattr(reader.telemetry, "enabled", lambda: True)
    monkeypatch.setattr(reader.telemetry, "oldest", stamps.append)
    monkeypatch.setattr(reader, "_read_one", lambda *_: "timeout")
    for _ in range(reader.MAX_ATTEMPTS):
        assert cli.main(args) == 1
    assert stamps == [1000000000] * (2 * reader.MAX_ATTEMPTS - 1) + [None]
    stamps.clear()
    assert cli.main(args) == 0
    assert stamps == [None]
    config.write_text(config.read_text().replace('"a"', '"new"'))
    monkeypatch.setattr(reader, "_read_one", lambda *_: ("no_speech", None, None, "[]", 0.0))
    assert cli.main(args) == 0
    assert stamps[-2:] == [1000000000, None]


@pytest.mark.parametrize("failed", [True, False])
def test_age_excludes_calls_handled_by_newer_watcher(queue, monkeypatch, failed):
    dbpath, _, _ = queue
    config = reader.Settings("http://127.0.0.1:9000/transcribe", "one", "a", "two", "b")
    stamps = []
    monkeypatch.setattr(reader.telemetry, "enabled", lambda: True)
    monkeypatch.setattr(reader.telemetry, "oldest", stamps.append)
    with listen_store.run(dbpath, {}, "transcribe") as (db, older):
        with listen_store.run(dbpath, {}, "transcribe") as (other, newer):
            with other:
                other.execute("UPDATE runs SET ended=datetime(1000000000, 'unixepoch')")
                other.execute(
                    "UPDATE runs SET ended=datetime(1000000100, 'unixepoch') WHERE id=?", (older,)
                )
                other.execute("UPDATE calls SET run=? WHERE id=2", (older,))
            result = "timeout" if failed else ("no_speech", None, None, "[]", 0.0)
            monkeypatch.setattr(reader, "_read_one", lambda *_: result)
            reader._process(other, newer, replace(config, version="new"), 1, Counter())
        stamps.clear()
        seen = []

        def read(row, config):
            seen.append(row["id"])
            return ("no_speech", None, None, "[]", 0.0)

        monkeypatch.setattr(reader, "_read_one", read)
        reader._process(db, older, config, None, Counter())
        assert seen == [2]
        assert stamps == [1000000100, None]
