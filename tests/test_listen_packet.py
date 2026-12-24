"""Generated packets on the private reader and command paths."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli, listen_fields
from airsweeper.synth import hdlc
from airsweeper.synth.scene import write_scene


@pytest.mark.parametrize(
    ("make", "baud"), [(hdlc.ax25_1200, 1200), (hdlc.ax25_9600, 9600), (hdlc.aprs, 1200)]
)
def test_packet_fields(make, baud):
    rng = np.random.default_rng(21)
    iq = make(rng, 3)
    frames = list(listen_fields.packets(iq, 48000, "ax25"))
    assert len(frames) >= 2
    assert all(
        row["speed"] == baud and row["source"] and row["destination"] for _, _, row in frames
    )
    assert all(bool(row["aprs"]) == (make is hdlc.aprs) for _, _, row in frames)
    assert all(
        bytes.fromhex(row["frame_hex"]).endswith(bytes.fromhex(row["info_hex"]))
        for _, _, row in frames
    )
    assert not list(listen_fields.packets(rng.permutation(iq), 48000, "ax25"))
    shifted = iq * np.exp(2j * np.pi * 18000 / 48000 * np.arange(len(iq)))
    assert not list(listen_fields.packets(shifted, 48000, "ax25"))


@pytest.mark.parametrize("mode", ["ax25", "il2p", "fx25", "pocsag-512-batch"])
def test_packet_cli(tmp_path, capsys, mode):
    from airsweeper.synth.packet import generate
    from airsweeper.synth.paging import weak_batch

    rng = np.random.default_rng(7)
    if mode == "ax25":
        iq = hdlc.ax25_1200(rng, 3)
    elif mode == "pocsag-512-batch":
        iq = weak_batch(rng, 5, 1)
    else:
        iq = generate(rng, 2, fx=mode == "fx25")
    write_scene(tmp_path / "recordings", "test", iq, 440000000, 48000)
    path = tmp_path / "private" / "listen.db"
    args = [
        "listen",
        "440",
        "--data",
        str(tmp_path),
        "--out",
        str(path.parent),
        "--database",
        str(path),
        "--mode",
        mode,
    ]
    assert cli.main(args) != 0
    assert not path.exists()
    outputs = []
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
        with closing(sqlite3.connect(path)) as db:
            outputs.append(
                db.execute("select fields,raw from messages where passed=1 order by id").fetchall()
            )
    assert outputs[0] and outputs[0] == outputs[1]
    for fields, raw in outputs[0]:
        row = json.loads(fields)
        assert row["decoder_version"] == 1
        if mode == "pocsag-512-batch":
            assert row["decoded"]["valid_words"] == 5
        else:
            assert bytes.fromhex(row["decoded"]["frame_hex"]) == raw
    assert "TEST1" not in str(capsys.readouterr())


def test_weak_batches():
    from airsweeper.listen_paging_batch import exact_batches
    from airsweeper.synth.paging import weak_batch

    rng = np.random.default_rng(4)
    x = weak_batch(rng, 5, 1)
    (batch,) = list(listen_fields.packets(x, 48000, "pocsag-512-batch"))
    assert [v["index"] for v in batch[2]["words"]] == list(range(5))
    assert batch[2]["sync_errors"] == 1
    assert not list(exact_batches(weak_batch(rng, 4, 1), 48000))
    assert not list(
        exact_batches(x * np.exp(2j * np.pi * 12000 / 48000 * np.arange(x.size)), 48000)
    )
    assert not list(exact_batches(rng.permutation(x), 48000))
    assert len(list(exact_batches(np.tile(x, 5), 48000))) == 5
