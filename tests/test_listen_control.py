"""Generated control channels through the private store and replay."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest
from scipy.signal import resample_poly

from airsweeper import cli
from airsweeper.listen import edacs, p25, smartnet
from airsweeper.listen.sync import receive
from airsweeper.synth import trunking as tx
from airsweeper.synth.scene import write_scene


@pytest.mark.parametrize(
    ("mode", "generator", "reader"),
    [
        ("smartnet", tx.make_smartnet, smartnet.frames),
        ("p25-data", tx.make_p25_control, p25.frames),
        ("edacs", tx.make_edacs, edacs.frames),
    ],
)
def test_control(tmp_path, mode, generator, reader):
    rng = np.random.default_rng(4)
    iq = generator(rng, 2)
    if mode == "smartnet":
        iq = resample_poly(iq, 4, 3)
    assert not list(reader(receive(rng.permutation(iq))))
    assert not list(reader(receive((iq * np.exp(0.5j * np.pi * np.arange(len(iq)))).astype("c8"))))
    write_scene(tmp_path / "recordings", "demo", iq, 440000000, 48000)
    path = tmp_path / "out" / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        mode,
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
                "select fields,raw from messages where protocol=? and passed=1 order by utc",
                (mode,),
            ).fetchall()
            assert 65 < len(rows) < 140
            fields = [json.loads(row[0])["decoded"] for row in rows]
            if mode == "edacs":
                assert fields[0]["data"] == 236597915
                assert all(len(raw) == 5 for _, raw in rows)
            elif mode == "smartnet":
                assert fields[0]["address"] == 57763 and fields[0]["command"] == 523
                assert fields[0]["group"]
            else:
                assert all(f["nac"] == 0x293 and f["duid"] == 7 for f in fields)
                assert {f["opcode"] for f in fields if f["type"] == "tsbk"} == {58, 59, 61}
                assert all(len(raw) in (8, 12) for _, raw in rows)
