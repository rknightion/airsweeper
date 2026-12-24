"""Exercise the public harvest entry point and its durable observation records."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest
from scipy.signal import resample_poly

from airsweeper.cli import main
from airsweeper.synth.gen2 import query
from airsweeper.synth.keying import train
from airsweeper.synth.ofdm import dvb_t
from airsweeper.synth.scene import write_scene

CENTRE = 600_000_000


@pytest.mark.parametrize("reader", ["dvbt-tps", "gen2-query", "carrier-keying"])
def test_signalling_only(tmp_path, reader):
    if reader == "dvbt-tps":
        rate, width = 10_000_000, 8_000_000
        x = resample_poly(dvb_t(np.random.default_rng(2), 0.26, 32, True), 35, 32)
    elif reader == "gen2-query":
        rate, width = 2_000_000, 400_000
        x = np.tile(query(12.5, "DSB"), 100)
    else:
        rate, width = 100_000, 10_000
        x = np.pad(train(0.01, rate), rate // 10, mode="edge")
    write_scene(tmp_path, "example", np.asarray(x, dtype=np.complex64), CENTRE, rate)
    args = [
        "harvest",
        "--data",
        str(tmp_path),
        "--retain",
        "--channel",
        f"{CENTRE}:{width}:{reader}",
    ]
    if reader == "dvbt-tps":
        args += ["--channel", f"{CENTRE}:{width}:observe"]
    assert main([*args, str(tmp_path)]) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        fields = db.execute("select fields from observations").fetchall()
        assert len(fields) == 1
        result = json.loads(fields[0][0])
        assert result["decoder"] == reader
        if reader == "dvbt-tps":
            assert result["metadata_only"]
            assert result["facts"]["code_rate"] == "2/3"
        elif reader == "gen2-query":
            assert result["facts"]["queries"] > 0
        else:
            assert result["facts"]["slow"]["morse"] >= 1
        assert result["measurements"][0]["name"] == "sample_rate"
        assert db.execute("select count(*) from intervals").fetchone() == (
            0 if reader == "dvbt-tps" else 1,
        )
        for table in ("calls", "messages"):
            assert db.execute(f"select count(*) from {table}").fetchone() == (0,)


def test_uncertain_channel_has_measurements(tmp_path):
    write_scene(tmp_path, "noise", np.ones(10000, np.complex64), CENTRE, 100000)
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--retain",
                "--channel",
                f"{CENTRE}:10000:gen2-query",
                str(tmp_path),
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        row = db.execute("select protocol,fields from observations").fetchone()
        assert row[0] == "unknown"
        assert json.loads(row[1])["facts"]["insufficient_rate"]


def test_two_unknown_observations_stay_separate(tmp_path):
    write_scene(tmp_path, "fixture", np.ones(10000, np.complex64), CENTRE, 100000)
    args = ["harvest", "--data", str(tmp_path), "--retain"]
    for mode in ("gen2-query", "carrier-keying"):
        args += ["--channel", f"{CENTRE}:10000:{mode}"]
    assert main([*args, str(tmp_path)]) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert {
            json.loads(row[0])["decoder"]
            for row in db.execute("select fields from observations where protocol='unknown'")
        } == {"gen2-query", "carrier-keying"}


def test_slow_keys_across_minutes(tmp_path):
    rate = 25000
    x = np.pad(train(2, rate), rate // 10, mode="edge")
    write_scene(tmp_path, "slow", x.astype(np.complex64), CENTRE, rate)
    assert (
        main(
            [
                "harvest",
                "--retain",
                "--data",
                str(tmp_path),
                "--channel",
                f"{CENTRE}:10000:carrier-keying",
                str(tmp_path),
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        rows = db.execute("select fields from observations order by sample_offset").fetchall()
        assert len(rows) == 3
        assert [json.loads(row[0])["facts"]["slow"]["morse"] for row in rows] == [0, 0, 1]


def test_cached_reader_build_survives_module_cleanup(monkeypatch):
    import sys

    from airsweeper.harvest.decode import build, registry

    detector = registry()["broadcast-fm"]
    build.cache_clear()
    monkeypatch.delitem(sys.modules, type(detector).__module__, raising=False)
    assert len(build("broadcast-fm")) == 64
