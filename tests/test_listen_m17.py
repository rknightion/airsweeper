"""Generated M17 SMS and link setup through the same channel as backfill."""

import json
import sqlite3
from contextlib import closing

import numpy as np

from airsweeper import cli
from airsweeper.listen.m17 import frames
from airsweeper.synth.fourfsk import make_m17
from airsweeper.synth.m17 import packet
from airsweeper.synth.scene import write_scene


def test_m17(tmp_path):
    text = "Two chunks, including a final £ sign"
    write_scene(tmp_path / "recordings", "demo", packet(text), 440000000, 48000)
    path = tmp_path / "out" / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        "m17-data",
        "--data",
        str(tmp_path),
        "--out",
        str(path.parent),
        "--database",
        str(path),
    ]
    assert cli.main(args) == 1
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
        with closing(sqlite3.connect(path)) as db:
            head, data = db.execute(
                "select fields,text,raw from messages where protocol='m17' and passed=1 order by utc"
            ).fetchall()
            fields = json.loads(head[0])["decoded"]
            assert fields["source"] == "TEST1" and fields["destination"] == "TEST2"
            assert len(head[2]) == 30 and data[1] == text
            assert data[2][1:-3] == text.encode()


def test_m17_checks():
    for iq in (
        packet("test", damage=True),
        packet("test", encrypted=True),
        make_m17(np.random.default_rng(2), 1),
    ):
        assert [item["type"] for _, item in frames(iq)] == ["link-setup"]
    good = packet("test")
    assert not list(frames(np.random.default_rng(12).permutation(good)))
    assert not list(frames((good * np.exp(0.5j * np.pi * np.arange(len(good)))).astype("c8")))
