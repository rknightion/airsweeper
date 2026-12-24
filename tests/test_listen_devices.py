"""Generated channels through the private database option and offline channel bank."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli
from airsweeper.synth import lora, srd, telemetry
from airsweeper.synth.scene import write_scene


def generated(mode):
    if mode == "lora":
        return np.pad(lora.packet(list(range(20)), 9, 250000, 43), 5000), 500000
    if mode == "wize-ld1200":
        return np.pad(telemetry.wize(np.random.default_rng(7)), (6000, 6000)), 48000
    gen = (
        srd.zigbee(checked=True)
        if mode == "zigbee-subghz"
        else next(g for g in srd.GENERATORS if g.type == mode)
    )
    return gen.make(np.random.default_rng(7), 1.0), int(gen.rate_hz)


@pytest.mark.parametrize(
    "mode",
    [
        "e9ca",
        "lora",
        "telemetry-crc8",
        "mbus-n-b",
        "ramses2",
        "mbus-2400",
        "wmbus",
        "wize-ld1200",
        "zigbee-subghz",
        "fhss-23000",
        "cc-76800",
        "si443x",
        "paired-fsk",
        "paired-2400",
        "v23-kermit",
        "zwave",
    ],
)
def test_command(tmp_path, mode):
    iq, rate = generated(mode)
    write_scene(tmp_path / "recordings", "test", np.asarray(iq, dtype="c8"), 440000000, rate)
    db = tmp_path / "store.db"
    args = [
        "listen",
        "440",
        "--mode",
        mode,
        "--data",
        str(tmp_path),
        "--out",
        str(tmp_path / "out"),
        "--database",
        str(db),
    ]
    assert cli.main(args) == 1
    assert not db.exists()
    counts = []
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute(
                "SELECT protocol,passed,check_kind,sample_offset,fields FROM messages"
            ).fetchall()
            assert rows
            for protocol, passed, check, sample, fields in rows:
                assert protocol == mode and passed == 1 and check and 0 <= sample < len(iq)
                assert json.loads(fields)["decoder"].startswith("listen_")
            counts.append(len(rows))
    assert counts[0] == counts[1]


def test_voice_slice_cannot_mask_wide_packet(tmp_path):
    iq, rate = generated("lora")
    recordings = tmp_path / "recordings"
    write_scene(recordings, "voice", np.zeros(48000, dtype="c8"), 440000000, 48000)
    # Offset the packet by 50 kHz to exercise the wider bank's oscillator.
    z = iq * np.exp(2j * np.pi * 50000 * np.arange(len(iq)) / rate)
    write_scene(recordings, "wide", z.astype("c8"), 439950000, rate)
    db = tmp_path / "output.db"
    assert (
        cli.main(
            [
                "listen",
                "440",
                "--mode",
                "lora",
                "--data",
                str(tmp_path),
                "--out",
                str(tmp_path / "out"),
                "--database",
                str(db),
                "--save-data",
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM messages WHERE protocol='lora'").fetchone() == (
            1,
        )


def test_repeated_frames_in_one_burst(tmp_path):
    from datetime import datetime

    rate = 240000
    frame = srd.e9ca(np.random.default_rng(11))
    iq = np.pad(np.tile(frame, 2), 12000)
    write_scene(tmp_path / "recordings", "test", iq.astype("c8"), 440000000, rate)
    db = tmp_path / "store.db"
    args = [
        "listen",
        "440",
        "--mode",
        "e9ca",
        "--data",
        str(tmp_path),
        "--out",
        str(tmp_path / "out"),
        "--database",
        str(db),
        "--save-data",
    ]
    assert cli.main(args) == 0
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "SELECT sample_offset,utc,fields FROM messages ORDER BY sample_offset"
        ).fetchall()
    assert len(rows) == 2
    a, b = rows
    assert json.loads(a[2])["decoded"] == json.loads(b[2])["decoded"]
    assert abs(b[0] - a[0] - len(frame)) < 48
    elapsed = (datetime.fromisoformat(b[1]) - datetime.fromisoformat(a[1])).total_seconds()
    assert elapsed == pytest.approx(len(frame) / rate, abs=0.0002)


@pytest.mark.parametrize("mode", ["cc-50000", "repeated-ppm", "fsk-30000", "fsk-2504"])
def test_coherent_and_observations(tmp_path, mode):
    from airsweeper.synth import cc50, pulses

    rng = np.random.default_rng(7)
    if mode == "cc-50000":
        g = cc50.GENERATORS[0]
        iq, rate = g.make(rng, 1.0), int(g.rate_hz)
    elif mode == "repeated-ppm":
        iq, rate = pulses.ppm(rng, 36, 3)
    elif mode == "fsk-30000":
        iq, rate = pulses.fsk(rng, 25)
    else:
        iq, rate = generated(mode)
    write_scene(tmp_path / "recordings", "test", iq.astype("c8"), 440000000, rate)
    db = tmp_path / "store.db"
    args = [
        "listen",
        "440",
        "--mode",
        mode,
        "--data",
        str(tmp_path),
        "--out",
        str(tmp_path / "out"),
        "--database",
        str(db),
        "--save-data",
    ]
    for _ in range(2):
        assert cli.main(args) == 0
        with closing(sqlite3.connect(db)) as conn:
            checked = conn.execute(
                "SELECT count(*) FROM messages WHERE protocol=? AND passed=1", (mode,)
            ).fetchone()[0]
            observed = conn.execute(
                "SELECT count(*) FROM observations WHERE protocol=?", (mode,)
            ).fetchone()[0]
            if mode == "cc-50000":
                assert checked > 0 and observed == 0
            else:
                assert checked == 0 and observed > 0
                assert conn.execute("SELECT count(*) FROM messages").fetchone() == (0,)
