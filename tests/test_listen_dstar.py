"""Synthetic D-STAR through the CLI and the single-channel reader."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli
from airsweeper.listen.dstar import frames
from airsweeper.synth.dstar import channel
from airsweeper.synth.scene import write_scene


def test_dstar(tmp_path):
    write_scene(tmp_path / "recordings", "demo", channel(), 440000000, 48000)
    path = tmp_path / "out" / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        "dstar-data",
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
            rows = db.execute(
                "select fields from messages where protocol='dstar' and passed=1 order by utc"
            ).fetchall()
            head, report, text = [json.loads(row[0])["decoded"] for row in rows]
            assert head["source"] == "TEST1" and head["suffix"] == "TST2"
            assert head["destination"] == "CQCQCQ"
            assert report["type"] == "dprs" and text["text"] == "HELLO FROM TEST"
            assert db.execute("select latitude,longitude from positions").fetchall() == [
                pytest.approx((1 + 2.5 / 60, 2 + 3.25 / 60))
            ]


def test_dstar_controls():
    iq = channel(bad=True)
    assert [f["type"] for _, f in frames(iq)] == ["header", "slow-text"]
    assert not list(frames(np.random.default_rng(3).permutation(iq)))
    assert not list(frames((iq * np.exp(0.5j * np.pi * np.arange(iq.size))).astype("c8")))


@pytest.mark.parametrize(
    "body,valid",
    [
        (b"GPGGA,124500,0102.50,S,00203.25,W,1,06,1.1,12.3,M,-1.5,M,,", True),
        (b"GNRMC,124500,A,0102.50,S,00203.25,W,1.2,54.0,020101,,,A", True),
        (b"GPRMC,124500,V,0102.50,S,00203.25,W,1.2,54.0,020101,,,N", False),
        (b"GPGGA,124500,0162.50,S,00203.25,W,1,06,1.1,12.3,M,-1.5,M,,", False),
    ],
)
def test_nmea_across_superframes(body, valid):
    from functools import reduce
    from operator import xor

    check = reduce(xor, body)
    for bad in (0, 1):
        data = b"$" + body + f"*{check ^ bad:02X}\r".encode()
        reports = [f for _, f in frames(channel(sentence=data)) if f["type"] == "nmea"]
        if bad:
            assert reports == []
            continue
        (report,) = reports
        assert report["frame_hex"] == data.hex()
        assert report["measurements"]
        assert ("latitude" in report) == valid
        if valid:
            assert report["latitude"] == pytest.approx(-1 - 2.5 / 60)
            assert report["longitude"] == pytest.approx(-2 - 3.25 / 60)
