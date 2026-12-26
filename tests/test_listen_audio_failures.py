"""Audio failures recorded by the transcription command without speech or models."""

import sqlite3
import subprocess
from contextlib import closing

import pytest

from airsweeper import cli, diagnostics, listen_store, listen_transcribe

_PROFILES = {
    "automatic": """python = "python"
directory = "weights"
[speech.airband]
endpoint = "http://127.0.0.1:9000/transcribe"
model = "specialist"
version = "1"
""",
    "http": """endpoint = "http://127.0.0.1:9000/transcribe"
model = "first"
verifier = "second"
verifier_version = "1"
""",
    "cohere": """python = "python"
directory = "weights"
parakeet = "verifier-weights"
verifier_version = "1"
""",
}


@pytest.mark.parametrize("profile", _PROFILES)
def test_transcribe_records_audio_failures(tmp_path, monkeypatch, profile):
    config = tmp_path / "speech.toml"
    config.write_text(
        '[speech]\nversion = "1"\n'
        + _PROFILES[profile]
        + f'\n[gpu]\nlock = "{tmp_path / "card"}"\n'
    )
    path = tmp_path / "calls.db"
    (tmp_path / "empty.mp3").touch()
    (tmp_path / "unreadable.mp3").mkdir()
    with listen_store.run(path, {}, "harvest") as (db, run):
        listen_store.write(
            db,
            run,
            tmp_path,
            [
                (
                    "calls",
                    {
                        "file": name,
                        "mode": "test",
                        "mhz": 440,
                        "utc": f"2025-01-01T00:00:0{i}Z",
                        "status": "audio",
                    },
                )
                for i, name in enumerate(("empty.mp3", "missing.mp3", "unreadable.mp3"))
            ],
        )

    def empty_decode(argv, *, input, **kwargs):
        # Simulate a successful FFmpeg decode that produces no samples.
        assert argv[0] == "ffmpeg" and input == b""
        return subprocess.CompletedProcess(argv, 0, stdout=b"")

    def free_gpu(argv, **kwargs):
        assert argv[0] == "nvidia-smi"
        return b"16000"

    def reject_http(*args, **kwargs):
        pytest.fail("audio failures must not reach a transcription server")

    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    monkeypatch.setattr(diagnostics, "run_program", empty_decode)
    monkeypatch.setattr(subprocess, "check_output", free_gpu)
    monkeypatch.setattr(listen_transcribe, "HTTPConnection", reject_http)
    assert cli.main(["listen", "transcribe", "--database", str(path), "--config", str(config)]) == 1

    with closing(sqlite3.connect(path)) as db:
        if profile == "automatic":
            query = "SELECT call,failure FROM automatic_transcripts ORDER BY call"
            documents = "SELECT call FROM automatic_document"
        else:
            query = "SELECT call,reason FROM transcript_failures ORDER BY call"
            documents = "SELECT call FROM transcript_document"
        assert db.execute(query).fetchall() == [
            (1, "invalid_audio"),
            (2, "missing_audio"),
            (3, "unreadable_audio"),
        ]
        assert db.execute(documents).fetchall() == []
