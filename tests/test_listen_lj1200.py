"""Generated tower rows. Fixed synthetic CRC and shortened BCH vectors."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli, listen_fields
from airsweeper.synth.lj1200 import tower
from airsweeper.synth.scene import write_scene

COMMAND = bytes.fromhex("550f1234289abcde2000")
SITE = bytes.fromhex("550f1234800ffabc5dec")
BCH = bytes.fromhex("550f40048d159e2763d6")
BAD = COMMAND[:-1] + b"\x01"


@pytest.mark.parametrize(("rate", "baud"), [(48000, 1200), (25000, 1190.25)])
def test_checked_tower(rate, baud):
    iq = tower([COMMAND, BAD, SITE], baud, rate)
    first, last = listen_fields.packets(iq, rate, "lj1200")
    at, check, row = first
    assert at == pytest.approx(0.125 + 128.5 / baud, abs=0.0004)
    assert check == "CRC-16/0x6F63"
    assert row["grid_sync_count"] == 3
    assert row["frame_hex"] == "289abcde2000"
    assert (row["vrc"], row["lrc"], row["crc"]) == (72, 44, 4)
    assert (row["function"], row["function_name"]) == (4, "activate")
    assert (row["address"], row["reply_code"]) == ("7B3D591", "35FLP")
    assert last[2]["function_name"] == "site-id"
    assert last[2]["parties"] == [{"scheme": "lj1200-site", "role": "sender", "value": "3D5FF00"}]
    assert last[0] - at == pytest.approx(160 / baud, abs=0.0006)
    assert last[2]["measurements"][-1]["value"] == pytest.approx(160 / baud, abs=0.0006)


def test_reject_controls():
    rng = np.random.default_rng(621)
    iq = tower([COMMAND, SITE, BCH])
    for x in (
        tower([BAD, b"\x2a\xd5" + SITE[2:], COMMAND[:4] + b"\x29" + COMMAND[5:]]),
        rng.permutation(iq),
        iq * np.exp(2j * np.pi * 0.35 * np.arange(len(iq))),
        rng.normal(size=len(iq)) + 1j * rng.normal(size=len(iq)),
    ):
        assert not list(listen_fields.packets(x, 48000, "lj1200"))


def test_tower_store(tmp_path):
    iq = tower([BAD, SITE, BCH])
    write_scene(tmp_path / "recordings", "test", iq, 440000000, 48000)
    path = tmp_path / "private" / "listen.db"
    for _ in range(2):
        assert (
            cli.main(
                [
                    "listen",
                    "440",
                    "--data",
                    str(tmp_path),
                    "--out",
                    str(path.parent),
                    "--database",
                    str(path),
                    "--mode",
                    "lj1200",
                    "--save-data",
                ]
            )
            == 0
        )
        with closing(sqlite3.connect(path)) as db:
            [(fields, raw), (second, body)] = db.execute(
                "select fields,raw from messages order by id"
            ).fetchall()
        assert body == BCH[2:]
        stored = json.loads(second)
        assert stored["check"] == "BCH(60,42) + odd parity"
        assert stored["decoded"]["information_bits"] == f"{0x123456789:042b}"
        assert "42 information bits" in stored["decoded"]["layout"]
        assert raw == SITE[4:]
        row = json.loads(fields)
        assert (row["decoder"], row["decoder_version"], row["passed"]) == ("lj1200", 2, True)


def test_isolated_row_at_block_boundary():
    iq = tower([SITE])[10500:15000]
    [(delay, _, row)] = listen_fields.packets(np.pad(iq, (191360, 0)), 48000, "lj1200")
    assert delay == pytest.approx(4, abs=0.0004)
    assert row["grid_sync_count"] == 1
    assert row["frame_hex"] == SITE[4:].hex()


def test_repeat_evidence():
    iq = tower([SITE])
    first, repeat = listen_fields.packets(
        np.r_[np.pad(iq, (0, 2 * 48000 - len(iq))), iq], 48000, "lj1200"
    )
    assert "repeat_interval" not in {m["name"] for m in first[2]["measurements"]}
    assert repeat[2]["measurements"][-1] == {
        "name": "repeat_interval",
        "unit": "s",
        "value": pytest.approx(2, abs=0.0004),
    }


@pytest.mark.parametrize(("rate", "baud"), [(25000, 1190.25), (48000, 1200)])
def test_mixed_layouts(rate, baud):
    iq = tower([BCH, COMMAND, bytes.fromhex("550f8eaf37bc048ff67d")], baud, rate)
    first, middle, last = listen_fields.packets(iq, rate, "lj1200")
    assert middle[1] == "CRC-16/0x6F63"
    assert middle[2]["function_name"] == "activate"
    assert first[1] == last[1] == "BCH(60,42) + odd parity"
    assert first[2]["information_bits"] == f"{0x123456789:042b}"
    assert last[2]["information_bits"] == f"{0x3ABCDEF0123:042b}"
    assert first[2]["frame_hex"] == BCH[2:].hex()
    assert not {"function", "address", "reply_code", "parties", "crc"}.intersection(first[2])


def test_bch_rejects_changed_parity_information_or_check():
    bad = [(int.from_bytes(BCH, "big") ^ (1 << bit)).to_bytes(10, "big") for bit in range(64)]
    assert not list(listen_fields.packets(tower(bad), 48000, "lj1200"))


def test_dual_check_does_not_infer_an_address():
    iq = tower([bytes.fromhex("550ff000000000000000")])
    [(_, check, row)] = listen_fields.packets(iq, 48000, "lj1200")
    assert check == "BCH(60,42) + odd parity and CRC-16/0x6F63"
    assert row["information_bits"] == "0" * 42
    assert "address" not in row
