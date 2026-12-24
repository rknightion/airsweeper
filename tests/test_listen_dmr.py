"""DMR data from synthetic transmissions through the private channel and store."""

import json
import sqlite3
from contextlib import closing

import numpy as np

from airsweeper import cli, listen_dmr
from airsweeper.synth import trunking
from airsweeper.synth.scene import mix, write_scene


def test_control_across_chunks_and_rejection():
    rng = np.random.default_rng(1)
    iq = trunking.make_dmr_tier3(rng, 6)
    noise = mix([], 0, 48000, 6, rng, noise_rms=0.06)

    def read(offset):
        return listen_dmr.read(
            iq * np.exp(2j * np.pi * offset * np.arange(iq.size) / 48000) + noise, 48000
        )

    rows, counts = read(120)
    assert counts == (99, 0)
    assert len(rows) == 99
    assert {fields["opcode"] for _, _, fields in rows} == {25, 40}
    assert all(fields["slot"] == 1 and fields["colour"] == 5 for _, _, fields in rows)
    assert np.allclose(np.diff([t for t, _, _ in rows]), 0.06, atol=0.0002)
    assert read(17600) == ([], (0, 0))
    assert listen_dmr.read(noise, 48000) == ([], (0, 0))
    assert listen_dmr.read(noise[:90], 48000) == ([], (0, 0))


def test_cli_control_saved_once(tmp_path):
    x = trunking.make_dmr_tier3(np.random.default_rng(1), 1)
    write_scene(tmp_path / "recordings", "dmr", x, 440000000, 48000)
    out = tmp_path / "saved"
    db = out / "listen.db"
    args = [
        "listen",
        "440",
        "--data",
        str(tmp_path),
        "--out",
        str(out),
        "--database",
        str(db),
        "--mode",
        "dmr-data",
    ]
    assert cli.main(args) != 0
    assert not db.exists()
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "select fields from messages where passed=1 and protocol='dmr' order by utc"
        ).fetchall()
    assert len(rows) == len(listen_dmr.read(x, 48000)[0]) >= 15
    data = json.loads(rows[0][0])
    assert data["decoder"] == "dmr-data" and data["decoder_version"] >= 1
    assert data["sample_offset"] > 0
    assert data["decoded"]["system"] == trunking.SYSTEM
    assert not list(out.glob("*.mp3"))


def test_packet_checks_at_each_rate():
    from airsweeper.synth.dmr_data import packet

    rng = np.random.default_rng(12)
    for kind, rate in ((7, "1/2"), (8, "3/4"), (10, "1")):
        for confirmed in (False, True):
            for damage in ["", "message", "block"] if confirmed else ["", "message"]:
                iq = packet(rng, kind, confirmed=confirmed, damage=damage)
                rows, _ = listen_dmr.read(iq, 48000)
                [(_, _, fields)] = rows
                assert fields["source"] == 1 and fields["destination"] == 2
                if damage:
                    assert "text" not in fields and "blocks_hex" not in fields
                else:
                    assert fields["text"] == "synthetic message"
                    assert fields["data_rate"] == rate
                    assert fields["message_check"] == "CRC-32"
                    assert len(fields["blocks_hex"]) == fields["blocks"]
                    assert fields["parties"] == [
                        {"scheme": "dmr-radio", "role": "sender", "value": "1"},
                        {"scheme": "dmr-radio", "role": "receiver", "value": "2"},
                    ]


def test_udt_location_and_privacy():
    from airsweeper.synth.dmr_data import packet

    rng = np.random.default_rng(2)
    for protected in (True, False):
        rows, _ = listen_dmr.read(packet(rng, udt=True, protected=protected), 48000)
        [(_, _, fields)] = rows
        if protected:
            assert fields["protected"] and "latitude" not in fields and "blocks_hex" not in fields
        else:
            assert fields["fix_time"] == "07:08:10"
            assert np.isclose(fields["latitude"], 1 + 2.0003 / 60)
            assert np.isclose(fields["longitude"], -4 - 5.0006 / 60)
            assert fields["speed_kmh"] == 4 * 1.852


def test_cli_stores_checked_packet_and_position(tmp_path):
    from airsweeper.synth.dmr_data import packet

    rng = np.random.default_rng(3)
    iq = np.concatenate(
        [
            packet(rng, 8, confirmed=True),
            packet(rng, udt=True),
            packet(rng, udt=True, protected=True),
        ]
    )
    write_scene(tmp_path / "recordings", "packets", iq, 440000000, 48000)
    db = tmp_path / "out" / "listen.db"
    for _ in range(2):
        assert (
            cli.main(
                [
                    "listen",
                    "440",
                    "--data",
                    str(tmp_path),
                    "--out",
                    str(db.parent),
                    "--database",
                    str(db),
                    "--mode",
                    "dmr-data",
                    "--save-data",
                ]
            )
            == 0
        )
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "select text,length(raw) from messages where text is not null"
        ).fetchall() == [("synthetic message", 12)]
        [(fmt, latitude, longitude)] = conn.execute(
            "select format,latitude,longitude from positions"
        )
        assert (
            fmt == "dmr-udt"
            and np.isclose(latitude, 1 + 2.0003 / 60)
            and np.isclose(longitude, -4 - 5.0006 / 60)
        )
        assert not conn.execute("pragma foreign_key_check").fetchall()


def test_alias_and_embedded_position_need_clear_call_and_checks():
    from airsweeper.synth.dmr_data import signalling_call

    for private, broken in ((False, False), (True, False), (False, True)):
        x = signalling_call(np.random.default_rng(5), private=private, broken=broken)
        rows, _ = listen_dmr.read(x, 48000)
        assert rows[0][2]["type"] == "voice link header"
        if private:
            assert len(rows) == 1 and "frame_hex" not in rows[0][2]
            continue
        assert [v["text"] for _, _, v in rows if "text" in v] == ([] if broken else ["samplecall"])
        fix = rows[-1][2]
        assert fix["type"] == "embedded GPS" and fix["latitude"] == -45 and fix["longitude"] == 90
        assert fix["source"] == rows[0][2]["source"] and fix["slot"] == 1


def test_control_services():
    from airsweeper.synth.dmr_data import signalling

    air = signalling(
        np.random.default_rng(1),
        [
            (3, bytes([159, 0, 2, 14, 0, 0, 3, 0, 0, 2])),
            (3, bytes([156, 0, 0, 0, 0, 0, 1, 0, 0, 2])),
            (3, bytes([159, 16, 0, 0, 0, 0, 3, 0, 0, 4])),
            (3, bytes([190, 16, 193, 128, 8, 0, 0, 0, 0, 0])),
            (3, bytes([131, 6, 0, 0, 4, 0, 0, 5, 40, 2])),
            (3, bytes([223, 16, 0, 0, 0, 0, 3, 0, 0, 4])),
            (6, bytes([14, 160, 0, 0, 3, 0, 0, 4, 1, 2])),
            (11, bytes(10)),
        ],
    )
    fields = [d for _, _, d in listen_dmr.read(air, 48000)[0]]
    registration, radio, alert, site, grant, protected, status, lip = fields
    assert registration["register"] and registration["source"] == 2
    assert radio["service"] == "radio check" and radio["destination"] == 1
    assert alert["service"] == "call alert" and alert["source"] == 4
    assert site["activity"] == [{"logical_slot": 1, "destination": 8, "group": True}]
    assert (
        grant["variant"] == "Connect Plus"
        and grant["grant_slot"] == 2
        and grant["destination"] == 5
    )
    assert protected["protected"] and "frame_hex" not in protected and not protected["parties"]
    assert status["status"] == 258 and lip["position_format"] == "dmr-lip"


def test_clear_udp_applications():
    from airsweeper.synth.dmr_data import packet

    rng = np.random.default_rng(6)
    for service, key, expected in (
        ((5016, "trial".encode("utf-16-be"), True), "text", "trial"),
        ((4007, b"0005" + "trial".encode("utf-16-le"), False), "text", "trial"),
        ((4005, bytes([0, 1, 4]), False), "action", "presence query"),
        ((4001, bytes([7, 9, 81, 0, 0, 0, 0, 0, 0, 0, 0]), False), "position_format", "dmr-lrrp"),
    ):
        rows, _ = listen_dmr.read(packet(rng, 7, confirmed=True, service=service), 48000)
        [(_, _, fields)] = rows
        assert fields[key] == expected and fields["destination_port"] == service[0]
        assert fields["message_check"] == "CRC-32" and fields["block_check"] == "CRC-9 and serial"
        rows, _ = listen_dmr.read(
            packet(rng, 7, confirmed=True, service=service, damage="message"), 48000
        )
        assert key not in rows[0][2] and "blocks_hex" not in rows[0][2]


def test_trunked_channel_definition_and_site_state():
    from airsweeper.synth.dmr_data import signalling

    definition = (7 << 46 | 123 << 36 | 40 << 23 | 124 << 13 | 56).to_bytes(8)
    air = signalling(
        np.random.default_rng(3),
        [
            (4, bytes([49, 0, 255, 240, 0, 0, 3, 0, 0, 4])),
            (5, bytes([177, 2]) + definition),
            (3, bytes([74, 104, 17, 35, 0, 1, 2, 3, 4, 5])),
            (3, bytes([11, 104, 8, 32, 0, 0, 0, 0, 0, 0])),
        ],
    )
    grant, state, adjacent = [d for _, _, d in listen_dmr.read(air, 48000)[0]]
    assert (
        grant["tx_hz"] == 123005000
        and grant["rx_hz"] == 124007000
        and grant["absolute_channel"] == 7
    )
    assert state["variant"] == "Hytera XPT" and state["states"] == [1, 2, 3]
    assert state["sequence"] == 1 and not state["parties"]
    assert adjacent["neighbours"] == [{"site": 1, "free_repeater": 2}]


def test_call_identity_stays_with_its_slot_and_transmission():
    from dataclasses import replace

    from airsweeper.listen.decoder import Call
    from airsweeper.listen.sync import Transmission
    from airsweeper.synth.dmr_data import signalling_call

    rows, _ = listen_dmr.read(signalling_call(np.random.default_rng(5)), 48000)
    t, check, link = rows[0]
    other = (t, check, dict(link, source=2, slot=2, protected=True))
    later = (t + 2, check, dict(link, source=3, protected=True))
    tx = Transmission(0, 48000, 0, "dmr")
    call = Call(None, 0, 1, slot=1)
    matched, fields = listen_dmr.voice_call(call, [*rows, other, later], tx)
    assert not matched.encrypted and matched.source == str(link["source"])
    assert fields["group"] and fields["colour"] == link["colour"]
    assert listen_dmr.voice_call(replace(call, slot=2), [*rows, other], tx)[0].encrypted
    ambiguous, fields = listen_dmr.voice_call(call, [*rows, (t, check, dict(link, source=3))], tx)
    assert ambiguous == call and fields["group"] is None
    assert listen_dmr.voice_call(replace(call, slot=None), rows, tx)[0].slot is None


def test_repeated_link_without_slot_does_not_hide_checked_group():
    from airsweeper.listen.decoder import Call
    from airsweeper.listen.sync import Transmission
    from airsweeper.synth import fourfsk

    iq = fourfsk.make_dmr_base(np.random.default_rng(2), 4)
    rows, _ = listen_dmr.read(iq, 48000)
    assert {link["slot"] for _, _, link in rows} == {1, None}
    tx = Transmission(0, len(iq), 0, "dmr")
    call = Call(None, 0, 4, 1, str(fourfsk.TALKGROUP), str(fourfsk.SOURCE), "CC 05")
    assert listen_dmr.voice_call(call, rows, tx)[1]["group"] is True
