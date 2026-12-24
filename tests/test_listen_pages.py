"""Invented paging transmissions, word checks, external process and local writer."""

import json
import sqlite3
import subprocess
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli, listen_paging
from airsweeper.synth import paging
from airsweeper.synth.scene import mix, write_scene


@pytest.mark.parametrize("mode", ["pocsag", "flex"])
def test_paging_export(tmp_path, monkeypatch, mode, capsys):
    def external(command, **kwargs):
        assert command[0] == "multimon-ng" and kwargs["check"]
        assert kwargs["capture_output"] and len(kwargs["input"]) > 22050
        page = b"POCSAG1200: Address:  1 Function: 3 Alpha: example"
        if mode == "flex":
            page = b"FLEX_NEXT|time|1600/4|00.000.A|0001|S|ALN|flags|example"
        return subprocess.CompletedProcess(
            command,
            0,
            b"\n".join([page, page, b"FLEX_NEXT|1600/4|00.000.A|BCH|POS|0:88|1:0|2:0|U:0"]),
        )

    monkeypatch.setattr(listen_paging.subprocess, "run", external)
    rng = np.random.default_rng(1)
    make = paging.make_pocsag if mode == "pocsag" else paging.make_flex
    iq = make(rng, 6)
    iq *= np.exp(2j * np.pi * 120 * np.arange(iq.size) / 48000)
    iq += mix([], 0, 48000, 6, rng, noise_rms=0.06)
    write_scene(tmp_path / "recordings", "sample", iq, 440000000, 48000)
    out = tmp_path / "saved"
    db = out / "listen.db"
    args = [
        "listen",
        "440",
        "--data",
        str(tmp_path),
        "--mode",
        mode,
        "--database",
        str(db),
        "--out",
        str(out),
    ]
    assert cli.main(args) != 0
    assert not db.exists()
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("select fields from messages where passed=1").fetchall()
    assert len(rows) == 2
    item = json.loads(rows[0][0])
    assert item["decoded"]["text"] == "example"
    assert item["decoded"]["address"] == ("0001" if mode == "flex" else 1)
    assert item["sample_offset"] == 0
    assert item["decoder"] == "multimon-ng" and item["decoder_version"] == 1
    assert 5.9 < item["decoded"]["time_window_s"] <= 6
    assert "example" not in str(capsys.readouterr())


def test_pager_noise_and_failure(monkeypatch):
    x = mix([], 0, 48000, 2, np.random.default_rng(9))

    def empty(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 0, b"POCSAG1200: Address:  1 Function: 2 Alpha: example"
        )

    monkeypatch.setattr(listen_paging.subprocess, "run", empty)
    assert listen_paging.read(x, 48000, "pocsag") == ([], (0, 0))

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "multimon-ng", stderr=b"private")

    monkeypatch.setattr(listen_paging.subprocess, "run", fail)
    with pytest.raises(ValueError, match=r"^multimon-ng failed to read the channel$"):
        listen_paging.read(x, 48000, "flex")
