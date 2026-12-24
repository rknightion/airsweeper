"""Exercise the optional transport with generated samples and a stand-in external reader."""

import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

from airsweeper import cli
from airsweeper.listen.decoder import decode
from airsweeper.listen.pool import decoder_pool
from airsweeper.listen.sync import Transmission
from airsweeper.storage import Folder
from airsweeper.synth import fourfsk
from airsweeper.synth.scene import write_scene

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux decoder launcher")


def _tool(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o700)
    return path


@pytest.fixture
def server(tmp_path):
    return _tool(
        tmp_path / "pool",
        r"""
import os, socket, wave
from pathlib import Path
base = Path(__file__).parent
with (base / "starts").open("a") as fp:
    print(os.getpid(), file=fp)
conn = socket.socket(fileno=0)
while True:
    args, [*fds], _, _ = socket.recv_fds(conn, 4096, 1)
    if not args:
        break
    assert args.split(b"\0") == [
        b"dsd-fme", b"-fs", b"-i", b"input.wav", b"-o", b"null", b"-7",
        b"calls", b"-P", b"-J", b"events", b"-Z", b"",
    ]
    os.fchdir(fds[0])
    os.close(fds[0])
    with wave.open("input.wav") as wav:
        assert wav.getframerate() == 48000
    if (base / "disconnect").exists():
        break
    Path("diagnostics").write_text("SLOT 1 TGT=1 SRC=1")
    Path("events").write_text("TGT: 1; SRC: 1; ENC;")
    conn.send(bytes([17 if (base / "fail").exists() else 0]))
""",
    )


def test_cli_pool_keeps_encryption_skip_and_reaps_parent(server, tmp_path, monkeypatch):
    _tool(tmp_path / "ffmpeg", "raise SystemExit(1)")
    monkeypatch.setenv("PATH", str(tmp_path))
    iq = fourfsk.make_dmr_base(np.random.default_rng(1), 2)
    write_scene(Folder(tmp_path).recordings, "sample", iq, 440_000_000, 48000)
    out = tmp_path / "result"
    args = ["listen", "440", "--data", str(tmp_path), "--out", str(out), "--decoder-pool"]
    assert cli.main([*args, str(tmp_path / "missing")]) != 0
    assert cli.main([*args, str(server)]) == 0
    [row] = [json.loads(line) for line in (out / "calls.jsonl").read_text().splitlines()]
    assert row["status"] == "encrypted-skip" and not row["file"]
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "starts").read_text()), 0)


def test_reuse_exit_and_disconnect(server, tmp_path):
    iq = fourfsk.make_dmr_base(np.random.default_rng(2), 2)
    tx = Transmission(0, iq.size, 0, "dmr")
    with decoder_pool(server) as decoder:
        assert decoder is not None

        def attempt(index: int):
            folder = tmp_path / str(index)
            folder.mkdir()
            calls, fixes = decode(decoder, folder, tx, iq)
            assert len(calls) == 1 and calls[0].encrypted and not fixes

        attempt(1)
        (tmp_path / "fail").touch()
        with pytest.raises(ValueError, match="status 17"):
            attempt(2)
        (tmp_path / "fail").unlink()
        attempt(3)
        assert len((tmp_path / "starts").read_text().splitlines()) == 1
        (tmp_path / "disconnect").touch()
        with pytest.raises(ValueError, match="unavailable"):
            attempt(4)
        (tmp_path / "disconnect").unlink()
        attempt(5)
        assert len((tmp_path / "starts").read_text().splitlines()) == 2
