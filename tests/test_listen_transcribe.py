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
                    "encrypted": i == 4,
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
