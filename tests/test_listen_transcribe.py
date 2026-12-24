"""Offline calls from generated speech envelopes and a synthetic speech server."""

import json
import shutil
import sqlite3
import subprocess
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli, listen_store, listen_transcribe
from airsweeper.synth.base import speech


def _reply(text):
    return {
        "language": "english",
        "segments": [
            {"text": text, "start": 0, "end": 3, "avg_logprob": -0.1, "no_speech_prob": 0.02}
        ],
    }


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg is needed to encode test MP3s")
def test_transcription_resume_and_replace(tmp_path, monkeypatch, capsys):
    rng = np.random.default_rng(3)
    database = tmp_path / "listen.db"
    config = tmp_path / "speech.toml"
    config.write_text("""[speech]
endpoint = "http://127.0.0.1:9000/v1/audio/transcriptions"
model = "first"
version = "a"
verifier = "second"
verifier_version = "b"
""")
    args = ["listen", "transcribe", "--database", str(database), "--config", str(config)]
    samples = speech(rng, 24000, 8000)
    rows = []
    for i, audio in enumerate(
        (samples, samples, np.zeros_like(samples), rng.normal(0, 0.05, len(samples)), samples)
    ):
        name = f"{i}.mp3"
        if i != 4:
            subprocess.run(
                [
                    "ffmpeg",
                    "-loglevel",
                    "error",
                    "-f",
                    "s16le",
                    "-ar",
                    "8000",
                    "-i",
                    "pipe:0",
                    str(tmp_path / name),
                ],
                input=(audio * 20000).astype("<i2").tobytes(),
                check=True,
                timeout=10,
            )
        rows.append(
            (
                "calls",
                {
                    "mode": "test",
                    "mhz": 440,
                    "utc": f"2025-01-01T00:00:0{i}Z",
                    "file": name,
                    "status": "audio",
                    "encrypted": None if i == 1 else i == 4,
                },
            )
        )
    with listen_store.run(database, {}) as (db, run):
        listen_store.write(db, run, tmp_path, rows)

    requests = []

    def request(endpoint, model, mp3):
        requests.append(model)
        if len(requests) == 3:
            raise TimeoutError("private response")
        return _reply("Generated phrase" if len(requests) < 5 else "Different phrase")

    monkeypatch.setattr(listen_transcribe, "_request", request)
    one = [*args, "--call", "2"]
    assert cli.main(one) == 0
    assert cli.main(args) == 1
    with closing(sqlite3.connect(database)) as db:
        row = db.execute(
            "select call,model,version,language,text,segments,trust from transcript_document"
        ).fetchone()
        assert db.execute(
            "select json_type(fields, '$.encrypted') from calls where id=2"
        ).fetchone() == ("null",)
        assert row[:5] == (2, "first", "a", "english", "Generated phrase")
        assert json.loads(row[5]) == [{"start": 0, "end": 3, "text": "Generated phrase"}]
        assert 0.9 < row[6] < 1
        assert cli.main(args) == 0
        assert cli.main(args) == 0
        assert requests == ["first", "second", "first", "first", "second"]
        assert db.execute(
            "select call,status,text from call_transcripts order by call"
        ).fetchall() == [
            (1, "speech_not_understood", None),
            (2, "transcribed", "Generated phrase"),
            (3, "no_speech", None),
            (4, "no_speech", None),
        ]
        config.write_text(config.read_text().replace('"a"', '"new"'))
        assert cli.main(one) == 0
        assert db.execute("select call,version,text from transcript_document").fetchall() == [
            (2, "new", "Different phrase")
        ]
        assert db.execute("select count(*) from call_transcripts").fetchone() == (4,)
        db.execute("update calls set mp3=NULL where id=2")
        assert db.execute("select count(*) from transcript_document").fetchone() == (0,)
        assert db.execute("select count(*) from messages").fetchone() == (0,)
    out, err = capsys.readouterr()
    assert "phrase" not in out + err and "private response" not in out + err


@pytest.mark.parametrize(
    "change",
    [
        {"text": "Thank you!"},
        {"avg_logprob": -2},
        {"no_speech_prob": 0.9},
        {"end": 50},
        {"text": "repeat repeat repeat repeat"},
        {"avg_logprob": float("nan")},
    ],
)
def test_unreliable_speech_is_not_searchable(change):
    result = _reply("Invented test")
    result["segments"][0].update(change)
    assert (
        listen_transcribe._candidate(result, speech(np.random.default_rng(3), 24000, 8000)) is None
    )


@pytest.mark.parametrize("host", ["example.org", "127.0.0.1@example.org", "example.org@127.0.0.1"])
def test_only_loopback(host):
    with pytest.raises(ValueError):
        listen_transcribe.Settings(f"http://{host}:9000/transcribe", "one", "1", "two", "1")


def test_speakers_reset_and_prefer_radio(tmp_path, monkeypatch):
    from airsweeper.listen_speakers import Speakers

    speakers = Speakers("model")
    vectors = {
        "a": np.array([1.0, 0.0]),
        "b": np.array([0.0, 1.0]),
        "uncertain": np.array([0.7, 0.7]),
    }
    monkeypatch.setattr(speakers, "_voice", vectors.__getitem__)
    with closing(sqlite3.connect(tmp_path / "test.db")) as db:
        db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE conversation_members(conversation,ordinal,call BIGINT PRIMARY KEY,copy_of);
        CREATE TABLE calls(id,protocol,source,mp3,encrypted);
        CREATE TABLE call_transcripts(call,status);
        INSERT INTO calls VALUES(1,'dmr','one','unavailable',0),(2,'dmr','two','unavailable',0),
        (3,'dmr','one','unavailable',0),(4,'nfm',NULL,'a',0),(5,'nfm',NULL,'b',0),
        (6,'nfm',NULL,'a',0),(7,'nfm',NULL,'uncertain',0),(8,'dmr',NULL,'b',0);
        INSERT INTO conversation_members SELECT CASE WHEN id<4 THEN 'first' WHEN id=8 THEN 'last'
        ELSE 'second' END,id,id,NULL FROM calls;
        INSERT INTO call_transcripts SELECT id,'speech_not_understood' FROM calls;
        """)
        assert speakers.update(db) == 8
        assert speakers.update(db) == 0
        assert db.execute(
            "select label,method from transcript_speakers order by call"
        ).fetchall() == [
            ("speaker 1", "radio"),
            ("speaker 2", "radio"),
            ("speaker 1", "radio"),
            ("speaker 1", "audio"),
            ("speaker 2", "audio"),
            ("speaker 1", "audio"),
            (None, "unknown"),
            ("speaker 1", "audio"),
        ]
        db.execute("delete from conversation_members")
        assert db.execute("select count(*) from transcript_speakers").fetchone() == (0,)


def test_gpu_budget_defers_before_inference(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: b"5100")
    with pytest.raises(BlockingIOError), listen_transcribe._gpu(tmp_path / "gpu.lock"):
        pytest.fail("started a speech request below the reserve")
