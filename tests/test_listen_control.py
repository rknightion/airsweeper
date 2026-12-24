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


def test_unconfirmed_packet():
    def burst(sap, damage, header_error=0, unit=12):
        head = np.unpackbits(np.frombuffer(bytes([0x35, sap, 0, 0, 1, 2, 130, 3, 0, 0]), np.uint8))
        header = np.concatenate(
            [head, tx.bits_of(tx.crc(head, 0x1021, 16) ^ 65535 ^ header_error, 16)]
        )
        data = np.unpackbits(np.arange(20, dtype=np.uint8))
        payload = np.concatenate(
            [data, tx.bits_of(tx.crc(data, 0x04C11DB7, 32) ^ 0xFFFFFFFF ^ damage, 32)]
        )
        return tx.p25_unit(
            unit,
            np.concatenate(
                [tx.p25_encode(header), tx.p25_encode(payload[:96]), tx.p25_encode(payload[96:])]
            ),
        )

    iq = tx.p25_iq(np.concatenate([burst(1, 0), burst(4, 0), burst(4, 1), burst(1, 0)]))
    packets = [fields for _, fields in p25.frames(receive(iq)) if fields["type"] == "packet"]
    (packet,) = packets
    assert packet["blocks"] == 2 and packet["data_hex"] == bytes(range(17)).hex()
    assert packet["parties"] == [{"scheme": "p25-radio", "role": "receiver", "value": "258"}]

    damaged_nid = burst(4, 0)
    damaged_nid[48:64] ^= 1
    single = tx.p25_iq(burst(4, 0))
    assert [row for _, row in p25.frames(receive(single))] == [packet]
    for bad in (
        damaged_nid,
        burst(4, 1),
        burst(4, 0, header_error=1),
        burst(4, 0, unit=7),
        burst(1, 0),
    ):
        assert not list(p25.frames(receive(tx.p25_iq(bad))))
    assert not list(p25.frames(receive(np.random.default_rng(8).permutation(single))))


def test_grant_updates():
    fields = p25._fields(bytes.fromhex("8200 3123 4567 8456 0002 0000"))
    assert fields["grants"] == [
        {"channel": 0x3123, "identifier": 3, "channel_number": 0x123, "talkgroup": 0x4567},
        {"channel": 0x8456, "identifier": 8, "channel_number": 0x456, "talkgroup": 2},
    ]


def test_edacs_standard_grants():
    first = (3 << 25) | (12 << 18) | (4 << 12) | 0x800 | 23
    voice = edacs._standard(first, 31 << 17)
    assert voice["digital"] and voice["emergency"] and voice["transmission_trunking"]
    assert voice["channel"] == 4 and voice["source"] == 1567 and voice["talkgroup"] == 23
    assert voice["parties"][1] == {"role": "group", "scheme": "edacs-group", "value": "23"}
    update = edacs._standard((7 << 25) | (3 << 22) | (1 << 20) | (7 << 15) | 0x4000 | 123, 77)
    assert update["destination"] == 123 and update["source"] == 77
    assert update["channel"] == 7 and update["digital"]
    assert not edacs._standard(6 << 25, 0)


def test_p25_tdma(tmp_path):
    iq = tx.tdma()
    rows = [f for _, f in p25.frames(receive(iq))]
    assert len(rows) == 12
    assert {f["variant"] for f in rows} == {"lcch", "facch", "sacch"}
    assert all(f["source"] == 33 and f["talkgroup"] == 7 for f in rows)
    assert all(f["nac"] == 0x293 for f in rows if f["variant"] == "lcch")
    assert not list(p25.frames(receive(tx.tdma(damage=True))))
    assert not list(p25.frames(receive(np.random.default_rng(31).permutation(iq))))

    assert not list(
        p25.frames(receive((iq * np.exp(0.5j * np.pi * np.arange(len(iq)))).astype("c8")))
    )
    write_scene(tmp_path / "recordings", "demo", iq, 440000000, 48000)
    path = tmp_path / "out" / "listen.db"
    assert (
        cli.main(
            [
                "listen",
                "440",
                "--mode",
                "p25-data",
                "--data",
                str(tmp_path),
                "--out",
                str(path.parent),
                "--database",
                str(path),
                "--save-data",
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT count(*) FROM messages WHERE protocol='p25-data' AND frame_type='mac' AND passed=1"
        ).fetchone() == (12,)


def test_tdma_grants_and_protected_ptt():
    def decode(mac):
        rows = [f for _, f in p25.frames(receive(tx.tdma(mac=bytes.fromhex(mac))))]
        assert len(rows) == 12
        return rows

    for row in decode("00 05 00 1201 0007 40 1202 0008 00 1203 0009"):
        assert [g["channel_number"] for g in row["grants"]] == [513, 514, 515]
        assert [g["encrypted"] for g in row["grants"]] == [False, True, False]
        assert [p["value"] for p in row["parties"]] == ["7", "8", "9"]
    for row in decode("00 c3 00 1201 2201 0007 42 1202 0008 1203 0009"):
        assert row["grants"][0]["receive_channel"] == 0x2201
        assert [g["talkgroup"] for g in row["grants"]] == [7, 8, 9]
    for row in decode("20 000000000000000000 84 0001 000021 0007"):
        assert row["encrypted"] and row["payload_skipped"]
        assert {p["role"] for p in row["parties"]} == {"sender", "group"}
        assert "frame_hex" not in row


@pytest.mark.parametrize(
    ("mode", "kind", "variant", "label"),
    [
        ("smartnet", "osw", None, "OSW parity and CRC10"),
        ("edacs", "control-word", "standard", "BCH and repetition"),
        ("dpmr-data", "cch", None, "paired CCH Hamming and CRC7"),
        ("nxdn-data", "scch", "idas", "LICH parity and adjacent SCCH CRC7"),
        ("nxdn-data", "voice-call", "sacch", "LICH parity and four SACCH CRC6"),
        ("nxdn-data", "voice-call", "facch1", "LICH parity and FACCH CRC"),
        ("nxdn-data", "voice-call", "facch2", "LICH parity and FACCH CRC"),
        ("nxdn-data", "data-packet", "facch1", "LICH parity, block CRC and packet CRC32"),
        ("nxdn-data", "data-packet", "facch2", "LICH parity, block CRC and packet CRC32"),
        ("p25-data", "nid", None, "NID BCH"),
        ("p25-data", "tsbk", None, "NID BCH and TSBK CRC16"),
        ("p25-data", "packet", "unconfirmed", "NID BCH, PDU CRC16 and CRC32"),
        ("p25-data", "mac", "sacch", "DUID, RS parity and MAC CRC12"),
        ("p25-data", "mac", "facch", "DUID, RS parity and MAC CRC12"),
        ("p25-data", "mac", "lcch", "DUID, RS parity and MAC CRC16"),
    ],
)
def test_control_check_label(tmp_path, monkeypatch, mode, kind, variant, label):
    from airsweeper import listen_store
    from airsweeper.listen import control
    from airsweeper.listen.bank import RATE
    from airsweeper.listen.recordings import Cut, utc

    hz = 440_000_000
    cut = Cut(
        tmp_path / "sample", utc("2026-01-01T00:00:00Z"), RATE, hz, RATE, "ci8", 128, 0, None, ()
    )
    fields = {"type": kind, "variant": variant}
    monkeypatch.setattr(
        getattr(control, mode.removesuffix("-data")), "frames", lambda bank: [(0, fields)]
    )
    batch = control.read(np.zeros(RATE // 10, "c8"), cut, hz, mode)
    with listen_store.run(tmp_path / "listen.db", {}) as store:
        listen_store.save_batch(store, tmp_path, {"path": str(cut.data)}, "one", vars(batch))
        (row,) = store[0].execute("SELECT variant,check_kind FROM messages")
        assert tuple(row) == (variant, label)
