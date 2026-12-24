"""Broadcast timing and network fields from generated downlink bursts."""

import json
import sqlite3
from contextlib import closing

import numpy as np
from scipy.signal import resample_poly

from airsweeper import cli
from airsweeper.listen.tetra import blocks
from airsweeper.synth.scene import write_scene
from airsweeper.synth.tetra import make_down, make_up


def test_broadcast(tmp_path):
    iq = resample_poly(make_down(np.random.default_rng(1), 6), 2, 3)
    write_scene(tmp_path / "recordings", "demo", iq, 440000000, 48000)
    path = tmp_path / "out" / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        "tetra-bsch",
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
            rows = db.execute(
                "select fields,raw from messages where protocol='tetra' and passed=1 order by utc"
            ).fetchall()
            assert 5 <= len(rows) <= 6
            offsets = []
            for fields, raw in rows:
                row = json.loads(fields)
                f = row["decoded"]
                assert f["parties"] == [
                    {"scheme": "tetra-network", "role": "network", "value": "999:13579"}
                ]
                assert f["frame"] == 18 and f["late_entry"] == 1
                assert len(raw) == 10 and raw[-1] & 15 == 0 and f["frame_bits"] == 76
                offsets.append(row["sample_offset"])
            assert min(np.diff(offsets)) > 45000


def test_no_broadcast():
    rng = np.random.default_rng(9)
    iq = resample_poly(make_down(rng, 3), 2, 3)
    assert not list(blocks(rng.permutation(iq)))
    assert not list(blocks((iq * np.exp(0.5j * np.pi * np.arange(len(iq)))).astype("c8")))
    assert not list(blocks(resample_poly(make_up(rng, 3), 2, 3)))


def test_clear_system_information():
    iq = resample_poly(make_down(np.random.default_rng(1), 3, sysinfo=True), 2, 3)
    info = [f for _, f in blocks(iq) if f["type"] == "sysinfo"]
    assert len(info) >= 2
    assert info[0]["measurements"] == [{"name": "main_carrier", "unit": "Hz", "value": 403081250}]
    assert info[0]["voice"] and info[0]["location_area"] == 1234
