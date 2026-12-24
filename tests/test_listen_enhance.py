"""Exercise the optional batch without distributing a model or recordings."""

import hashlib
import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from airsweeper import cli
from airsweeper import listen_enhance as enhance


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setattr(enhance, "SIZE", 5)
    monkeypatch.setattr(enhance, "SHA256", hashlib.sha256(b"model").hexdigest())
    target = tmp_path / "weights.onnx"
    target.write_bytes(b"model")
    return target


def test_fetch_and_verify_before_use(model, monkeypatch, capsys):
    model.unlink()
    args = ["listen", "enhance", "--model", str(model)]

    def fetch(url, timeout):
        assert url == enhance.URL and timeout
        return io.BytesIO(b"model")

    monkeypatch.setattr(enhance.urllib.request, "urlopen", fetch)
    assert cli.main([*args, "--fetch"]) == 0
    assert "Apache 2.0" in capsys.readouterr().out
    assert model.read_bytes() == b"model"
    model.write_bytes(b"other")
    assert cli.main([*args, "--out", str(model.parent)]) == 1
    assert cli.main([*args, "--fetch"]) == 1
    assert model.read_bytes() == b"other"
    model.unlink()
    monkeypatch.setattr(enhance.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b"other"))
    assert cli.main([*args, "--fetch"]) == 1
    assert not model.exists()


@pytest.mark.parametrize("database", [False, True])
def test_only_analogue_copies_keep_transcription_source(tmp_path, model, monkeypatch, database):
    row = {
        "recording": "generated",
        "utc": "2025-01-01T00:00:00Z",
        "mode": "airband-am",
        "file": "call.mp3",
        "status": "audio",
        "encrypted": None,
    }
    rows = [
        row,
        dict(row, mode="dmr", file="digital.mp3"),
        dict(row, mode="broadcast-fm", file="fm.mp3"),
        dict(row, encrypted=True, file="private.mp3"),
        dict(row, status="failed", file="bad.mp3"),
        dict(row, file="../outside.mp3"),
        dict(row, file="alias.mp3"),
        dict(row, file="call.aac"),
    ]
    report = tmp_path / "calls.jsonl"
    original = "".join(
        json.dumps(dict(v, frequency_hz=10000 + i)) + "\n" for i, v in enumerate(rows)
    )
    report.write_text(original)
    source = tmp_path / "call.mp3"
    source.write_bytes(b"original")
    (tmp_path / "alias.mp3").symlink_to(source)
    db = tmp_path / "listen.db"
    assert cli.main(["listen", "import", "--database", str(db), str(tmp_path)]) == 0
    args = ["listen", "enhance", "--model", str(model)]
    args += ["--database", str(db)] if database else ["--out", str(tmp_path)]

    def read(stream, dtype):
        assert stream.read() == b"original"
        return np.ones(2), 8000

    def write(name, audio, rate, **kwargs):
        Path(name).write_bytes(b"copy")

    def process(data, rate, **kwargs):
        assert kwargs["onnx_path"] == model
        return data

    monkeypatch.setattr(
        enhance,
        "import_module",
        lambda name: SimpleNamespace(read=read, write=write, enhance=process),
    )

    def run(command, *, input, check):
        assert json.loads(input) == [str(source)]
        return SimpleNamespace(returncode=enhance._batch(model, json.loads(input)))

    monkeypatch.setattr(enhance.subprocess, "run", run)
    assert cli.main(args) == 0
    copy = tmp_path / "call.listening.mp3"
    assert copy.read_bytes() == b"copy" and copy.stat().st_mode & 0o077 == 0
    assert cli.main(args) == 0
    assert source.read_bytes() == b"original" and report.read_text() == original
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT mp3 FROM calls WHERE frequency_hz=10000").fetchone() == (
            str(source),
        )
