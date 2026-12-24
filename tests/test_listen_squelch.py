"""Generated signalling by itself and through the private SQLite writer."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli, listen_squelch
from airsweeper.synth.analogue import squelch
from airsweeper.synth.scene import mix, write_scene


@pytest.mark.parametrize("clock", [0.99, 1.0, 1.01])
def test_squelch_clock_and_controls(clock):
    x = squelch(3, clock)
    noise = mix([], 0, 48000, 3, np.random.default_rng(42), noise_rms=0.18)
    rows, counts = listen_squelch.read(x + noise, 48000)
    assert counts == (1, 0)
    [(t, check, fields)] = rows
    assert "Golay" in check and t < 0.2
    assert fields["dcs_code"] == "023"
    assert fields["measurements"][0]["value"] == pytest.approx(134.4 * clock, abs=0.3)
    wrong = x * np.exp(2j * np.pi * 17000 * np.arange(x.size) / 48000)
    for other in (noise, wrong + noise, squelch(3, clock, broken=True) + noise, x[:30000]):
        assert listen_squelch.read(other, 48000) == ([], (0, 0))


def test_squelch_without_voice(tmp_path):
    write_scene(tmp_path / "recordings", "tone", squelch(2), 440000000, 48000)
    out = tmp_path / "out"
    db = out / "listen.db"
    args = [
        "listen",
        "440",
        "--data",
        str(tmp_path),
        "--mode",
        "dcs",
        "--out",
        str(out),
        "--database",
        str(db),
    ]
    assert cli.main(args) != 0
    assert not db.exists()
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
    with closing(sqlite3.connect(db)) as conn:
        [(fields,)] = conn.execute(
            "select fields from messages where passed=1 and protocol='dcs'"
        ).fetchall()
    row = json.loads(fields)
    assert row["decoder"] == "dcs" and row["decoder_version"] == 1
    assert row["sample_offset"] >= 0 and row["decoded"]["dcs_code"] == "023"
    assert not list(out.glob("*.mp3"))
