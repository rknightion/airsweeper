"""DMR data from synthetic transmissions through the private channel and store."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest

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


def _voice_call(call, rows, tx, privacy=(), decoded=()):
    calls = decoded or [call]
    return listen_dmr.voice_calls(calls, rows, tx, privacy)[calls.index(call)]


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
    matched, fields = _voice_call(call, [*rows, other, later], tx)
    assert not matched.encrypted and matched.source == str(link["source"])
    assert fields["group"] and fields["colour"] == link["colour"]
    assert _voice_call(replace(call, slot=2), [*rows, other], tx)[0].encrypted
    ambiguous, fields = _voice_call(call, [*rows, (t, check, dict(link, source=3))], tx)
    assert ambiguous == call and fields["group"] is None
    assert _voice_call(replace(call, slot=None), rows, tx)[0].slot is None


def test_repeated_link_without_slot_does_not_hide_checked_group():
    from airsweeper.listen.decoder import Call
    from airsweeper.listen.sync import Transmission
    from airsweeper.synth import fourfsk

    iq = fourfsk.make_dmr_base(np.random.default_rng(2), 4)
    rows, _ = listen_dmr.read(iq, 48000)
    assert {link["slot"] for _, _, link in rows} == {1, None}
    tx = Transmission(0, len(iq), 0, "dmr")
    call = Call(None, 0, 4, 1, str(fourfsk.TALKGROUP), str(fourfsk.SOURCE), "CC 05")
    assert _voice_call(call, rows, tx)[1]["group"] is True
    protected = [(t, check, dict(link, protected=True)) for t, check, link in rows]
    separate = listen_dmr.voice_calls([], protected, tx)
    assert len(separate) == len(protected)
    assert {event.slot for event, _ in separate} == {1, None}
    assert all(event.source == call.source and fields["group"] for event, fields in separate)
    assert len(listen_dmr.voice_calls([call], protected, tx)) == 1


def test_short_control_identifies_sites_only_after_all_checks():
    from airsweeper.synth.dmr_data import short_control

    rng = np.random.default_rng(17)
    for word, expected in [
        (
            2 << 24 | (1 << 12 | 13 << 5 | 22) << 10 | 512 | 77,
            {
                "variant": "Tier III",
                "model": "small",
                "network": 13,
                "site": 22,
                "registration_required": True,
                "common_slot_counter": 77,
            },
        ),
        (
            3 << 24 | (3 << 12 | 2 << 10 | 999) << 10,
            {"model": "huge", "network": 2, "site": 999, "composite_control": False},
        ),
        (
            10 << 24 | 303 << 12 | 54 << 4,
            {"variant": "Connect Plus", "network": 303, "site": 54, "service": "control channel"},
        ),
        (9 << 24 | 7 << 12 | 4 << 4, {"service": "traffic channel", "network": 7, "site": 4}),
        (
            15 << 24 | 16 << 16 | 9 << 8 | 11 << 3,
            {"variant": "Capacity Plus", "site": 11, "rest_slot": 9},
        ),
        (
            8 << 24 | 104 << 16 | 5 << 12 | 3 << 8 | 99,
            {
                "variant": "Hytera XPT",
                "free_repeater": 5,
                "priority_repeater": 3,
                "priority_hash": 99,
            },
        ),
    ]:
        rows, counts = listen_dmr.read(short_control(rng, word), 48000)
        [(_, check, fields)] = rows
        assert counts == (1, 0) and "CRC-8" in check and fields["slot"] is None
        assert fields["colour"] == 5 and expected.items() <= fields.items()
        assert int(fields["frame_hex"], 16) >> 12 == word and not fields["parties"]
    for damage in ("tact", "parity", "crc"):
        assert not listen_dmr.read(short_control(rng, 2 << 24, damage=damage), 48000)[0]


def test_linked_sites_and_repeater_assignments():
    from airsweeper.synth.dmr_data import signalling, vendor_control

    rng = np.random.default_rng(17)
    neighbour = 2 << 12 | 5 << 8 | 79
    local = (17 << 3 | 5) << 2 | 3
    parms = (6 << 19 | neighbour << 5).to_bytes(3)
    iq = signalling(
        rng,
        [
            (3, bytes([168, 0]) + parms + local.to_bytes(2) + bytes([0xCB, 1, 23])),
            (3, bytes([187, 16, 195, 42, 0x27, 0x39, 0, 0, 0, 0])),
            (3, bytes([74, 104, 0x28, 0, 111, 0, 0, 0, 0, 0])),
        ],
    )
    site, linked, xpt = [d for _, _, d in listen_dmr.read(iq, 48000)[0]]
    assert (site["network"], site["site"], site["partition"]) == (17, 5, 3)
    assert site["neighbour"] == {
        "model": "large",
        "network": 5,
        "site": 79,
        "connected": True,
        "confirmed_priority": 1,
        "adjacent_priority": 3,
        "channel": 279,
    }
    assert linked["linked_sites"] and linked["site"] == 5 and linked["rest_slot"] == 3
    assert linked["neighbours"] == [{"site": 2, "rest_slot": 7}, {"site": 3, "rest_slot": 9}]
    assert xpt["slot_states"][0] == {"logical_slot": 7, "state": 2, "target_hash": 111}
    assert not xpt["parties"]
    wide = vendor_control(rng, [4, 16, 0, 0, 0, 77, 8, 1, 1])
    row = listen_dmr.read(wide, 48000)[0][0][2]
    assert row["variant"] == "Linked Capacity Plus" and row["rest_slot"] == 8
    assert (row["source"], row["destination"], row["group"]) == (257, 77, True)
    grant = vendor_control(rng, [9, 104, 0x30, 0x42, 0, 77, 0, 1, 1], terminator=True)
    row = listen_dmr.read(grant, 48000)[0][0][2]
    assert row["type"] == "channel grant" and row["channel"] == 3 and row["free_repeater"] == 4
    assert row["source"] == 257 and row["destination"] == 77 and row["group"] is None


def test_hytera_tier_three_and_multiblock_capacity_activity():
    from airsweeper.synth.dmr_data import signalling

    rng = np.random.default_rng(62)
    initial = bytes([190, 16, 130, 255, 1, 2, 3, 4, 5, 6])
    final = bytes([190, 16, 66, 7, 8, 128, 9, 0, 0, 0])
    air = signalling(
        rng,
        [
            (3, bytes([153, 104, 0, 0, 0, 0, 36, 0, 0, 1])),
            (3, bytes([168, 8, 48, 0, 0, 0, 36, 0, 0, 9])),
            (3, bytes([232, 104, 48, 0, 0, 0, 36, 0, 0, 9])),
            (3, initial),
            (3, final),
            (3, initial),
            (3, bytes([190, 16, 67]) + final[3:]),
        ],
    )
    aloha, adjacent, protected, first, last, _, wrong = [
        d for _, _, d in listen_dmr.read(air, 48000)[0]
    ]
    assert aloha["variant"] == "Hytera Tier III" and aloha["site"] == 1 and aloha["network"] == 1
    assert adjacent["neighbour"]["channel"] == 9 and adjacent["variant"] == "Hytera Tier III"
    assert protected["protected"] and "neighbour" not in protected
    assert "activity" not in first and "activity" not in wrong
    assert [item["destination"] for item in last["activity"]] == list(range(1, 10))
    assert len(last["parties"]) == 9


def test_short_link_stored_once(tmp_path):
    from airsweeper.synth.dmr_data import short_control

    x = short_control(np.random.default_rng(17), 10 << 24 | 303 << 12 | 54 << 4)
    write_scene(tmp_path / "recordings", "short", x, 440000000, 48000)
    out = tmp_path / "saved"
    db = out / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        "dmr-data",
        "--data",
        str(tmp_path),
        "--out",
        str(out),
        "--database",
        str(db),
        "--save-data",
    ]
    for _ in range(2):
        assert cli.main(args) == 0
    with closing(sqlite3.connect(db)) as conn:
        [(variant, raw, fields)] = conn.execute(
            "select variant,raw,fields from messages where passed=1"
        )
        assert variant == "Connect Plus" and len(raw) == 5
        assert json.loads(fields)["decoded"]["network"] == 303


def test_only_checked_encryption_blocks_voice(tmp_path):
    from dataclasses import replace

    from airsweeper.listen.decoder import Call
    from airsweeper.listen.sync import Transmission
    from airsweeper.synth.dmr_data import signalling_call

    rows, _ = listen_dmr.read(signalling_call(np.random.default_rng(5)), 48000)
    t, check, link = rows[0]
    tx = Transmission(0, 48000, 0, "dmr")
    call = Call(tmp_path / "audio.wav", 0, 1, slot=1)
    for evidence in (
        [],
        [(t, check, dict(link, slot=None))],
        [*rows, (t, check, dict(link, source=3))],
    ):
        saved, _ = _voice_call(call, evidence, tx)
        assert saved.encrypted is None and saved.wav == call.wav
    end = (t, check, dict(link, type="voice link terminator"))
    clear, _ = _voice_call(call, [end], tx)
    assert clear.encrypted is False and clear.wav == call.wav
    for later in (dict(link, protected=True), dict(link, type="privacy header")):
        held, _ = _voice_call(call, [*rows, (t + 0.3, check, later)], tx)
        assert held.encrypted is True and held.wav is None
    held, _ = _voice_call(replace(call, encrypted=True), rows, tx)
    assert held.encrypted is True and held.wav is None
    # A grid can span two slots. Neither a detector hint nor an unchecked
    # frame may overturn a checked clear link for this call.
    unchecked = (t + 0.3, "", dict(link, protected=True))
    saved, _ = _voice_call(call, [*rows, unchecked], replace(tx, encrypted=True))
    assert saved.encrypted is False and saved.wav == call.wav
    named = replace(call, source=str(link["source"]), talkgroup=str(link["destination"]))
    other = (t + 0.3, check, dict(link, source=3, protected=True))
    saved, _ = _voice_call(named, [*rows, other], tx)
    assert saved.encrypted is False and saved.wav == call.wav


@pytest.mark.parametrize("colour", [5, 6])
@pytest.mark.parametrize("code", ["CC 05", ""])
def test_late_emb_privacy_after_damaged_fragment(tmp_path, colour, code):
    from airsweeper.listen.decoder import Call
    from airsweeper.listen.sync import Transmission
    from airsweeper.synth import fourfsk as f

    rng = np.random.default_rng(9)
    bursts = f.dmr_superframe(rng, f.BS_VOICE)
    bursts[1][108] ^= 1
    private = f.by_rows(f.bits_of(colour << 3 | 4, 7), f.RESIDUE_16_7, 9)
    bursts[5][108:116], bursts[5][148:156] = private[:8], private[8:]
    idle = f.dmr_data(f.DATA_IDLE, f.IDLE, f.BS_DATA)
    first = [idle, f.dmr_header(f.LC_HEADER, f.BS_DATA), *bursts, idle]
    iq = f.dmr_iq(f.dmr_downlink(rng, first, [idle] * len(first)))
    privacy = []
    rows, _ = listen_dmr.read(iq, 48000, privacy=privacy)
    assert len(rows) == 1 and not rows[0][2]["protected"]
    assert len(privacy) == 1
    tx = Transmission(0, len(iq), 0, "dmr")
    call = Call(tmp_path / "audio.wav", 0, 0.5, slot=1, code=code)
    (voice, fields), *separate = listen_dmr.voice_calls([call], rows, tx, privacy)
    assert fields["colour"] == 5
    if colour == 5:
        assert voice.encrypted is True and voice.wav is None and not separate
    else:
        assert voice.encrypted is False and voice.wav == call.wav
        [(event, info)] = separate
        assert event.encrypted and event.slot == 1 and info["colour"] == 6
        # The indication is on burst F, six slot cycles after the link header.
        assert abs(event.sample / 48000 - rows[0][0] - 0.36) < 0.001


def test_slotless_anonymous_wav_cannot_take_another_calls_link(tmp_path):
    from airsweeper.listen.decoder import Call
    from airsweeper.listen.sync import Transmission
    from airsweeper.synth.dmr_data import signalling_call

    rows, _ = listen_dmr.read(signalling_call(np.random.default_rng(5)), 48000)
    link = rows[0][2]
    tx = Transmission(0, 48000, 0, "dmr")
    named = Call(tmp_path / "one.wav", 0, 0.5, 1, str(link["destination"]), str(link["source"]))
    anonymous = Call(tmp_path / "two.wav", 24000, 0.5)
    calls = [named, anonymous]
    clear, _ = _voice_call(named, rows, tx, decoded=calls)
    assert clear.encrypted is False and clear.wav == named.wav
    saved, _ = _voice_call(anonymous, rows, tx, decoded=calls)
    assert saved.encrypted is None and saved.wav == anonymous.wav
    assert not saved.source and not saved.talkgroup


def test_pi_destination_stays_with_the_checked_burst(tmp_path):
    from airsweeper.listen.decoder import Call
    from airsweeper.listen.sync import Transmission
    from airsweeper.synth.dmr_data import signalling

    iq = signalling(np.random.default_rng(9), [(0, bytes(7) + (23).to_bytes(3))])
    rows, _ = listen_dmr.read(iq, 48000)
    tx = Transmission(0, len(iq), 0, "dmr")
    call = Call(tmp_path / "audio.wav", 0, 0.2, slot=1, talkgroup="24", code="CC 05")
    (voice, _), (event, fields) = listen_dmr.voice_calls([call], rows, tx)
    assert voice.wav == call.wav and voice.encrypted is None
    assert event.talkgroup == "23" and event.encrypted and fields["colour"] == 5
    assert fields["parties"][0]["value"] == "23"


@pytest.mark.parametrize("other", [{"slot": 2}, {"colour": 6}])
def test_other_slot_or_colour_cannot_retime_a_wav(monkeypatch, tmp_path, other):
    from airsweeper.listen.decoder import Call, _locate
    from airsweeper.listen.sync import Transmission

    link = {"type": "voice link header", "source": 1, "destination": 2, "slot": 1, "colour": 5}
    link.update(other)
    monkeypatch.setattr(listen_dmr, "read", lambda *_: ([(6, "checked", link)], (1, 0)))
    tx = Transmission(0, 8 * 48000, 0, "dmr")
    call = Call(tmp_path / "audio.wav", 0, 1, 1, "2", "1", "CC 05")
    calls, _ = _locate(tx, np.zeros(tx.stop, "c8"), [call], [])
    assert calls == [call]
