"""Generated Fusion channels through listen and its private writer."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli
from airsweeper.listen.fusion import frames
from airsweeper.synth.fusion import channel, frame
from airsweeper.synth.scene import write_scene

NAMES = b"GROUP     TEST      DOWN      UP        "


def test_fusion(tmp_path):
    gps = bytes.fromhex("01 22 62 00 00 30 31 30 52 55 30 78 5b 35 00 00 00 00 03")
    iq = channel(
        frame(0, NAMES, kind=0), frame(6, gps[:10]), frame(7, gps[10:] + bytes([sum(gps) % 256]))
    )
    write_scene(tmp_path / "recordings", "demo", iq, 440000000, 48000)
    path = tmp_path / "out" / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        "fusion-data",
        "--data",
        str(tmp_path),
        "--out",
        str(path.parent),
        "--database",
        str(path),
    ]
    assert cli.main(args) == 1
    assert not path.exists()
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("select latitude,longitude from positions").fetchall() == [
                pytest.approx((1 + 2.5 / 60, 2 + 3.25 / 60))
            ]
            rows = db.execute(
                "select fields,length(raw) from messages where frame_type='header'"
            ).fetchall()
            assert len(rows) == 1 and rows[0][1] == 50
            fields = json.loads(rows[0][0])["decoded"]
            assert fields["source"] == "TEST" and fields["uplink"] == "UP"
            assert {"role": "destination", "value": "GROUP", "scheme": "ysf-group"} in fields[
                "parties"
            ]
            assert db.execute(
                "select count(*) from messages where protocol='ysf' and raw is not null"
            ).fetchone() == (3,)


def test_channel_checks():
    iq = channel(
        frame(0, NAMES[:20], mode=0),
        frame(1, NAMES[:20], mode=0, damage=True),
        frame(0, NAMES, mode=1),
        frame(0, b"A    B    C    D    ", mode=3),
    )
    rows = [item for _, item in frames(iq)]
    assert [r["variant"] for r in rows] == ["vd1", "vd1", "data-fr", "voice-fr"]
    assert rows[0]["source"] == "TEST" and "dch1_hex" not in rows[1]
    assert rows[2]["downlink"] == "DOWN" and rows[3]["relay_id"] == "C"
    assert not list(frames(channel(frame(0, NAMES[:10], damage=True))))
    assert not list(frames(np.random.default_rng(37).permutation(iq)))
    assert not list(frames((iq * np.exp(0.5j * np.pi * np.arange(len(iq)))).astype("c8")))
