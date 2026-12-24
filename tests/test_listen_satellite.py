"""Private beacon packets and unverified homing observations."""

from datetime import UTC, datetime

import numpy as np
import pytest

from airsweeper import listen_store
from airsweeper.listen import decode_channel
from airsweeper.listen.recordings import Cut
from airsweeper.synth import satellite as sat


def receive(folder, iq, mode="beacon-406", rate=24000, hz=406025000):
    cut = Cut(
        folder / "absent.sigmf-data",
        datetime(2026, 1, 1, tzinfo=UTC),
        rate,
        hz,
        0,
        "ci8",
        128,
        len(iq),
        None,
        (),
    )
    batch = decode_channel(cut, hz, iq.astype("c8"), mode, work=folder, channel_rate=rate)
    with listen_store.run(folder / "listen.db", {}) as store:
        for _ in range(2):
            listen_store.save_batch(store, folder, {"path": str(cut.data)}, "key", vars(batch))
        db, _ = store
        assert db.execute("select count(*) from messages").fetchone()[0] == len(
            batch.messages
        ) + len(batch.positions)
        assert db.execute("select count(*) from observations").fetchone()[0] == len(
            batch.observations
        )
        assert [tuple(r) for r in db.execute("select latitude,longitude from positions")] == [
            (r["latitude"], r["longitude"]) for r in batch.positions
        ]
    return batch


@pytest.mark.parametrize("long", [True, False])
def test_private_beacon(tmp_path, long):
    iq = (sat.beacon if long else sat.beacon_short)(np.random.default_rng(7), 2)
    (packet,) = receive(tmp_path, np.pad(iq, (18000, 0))).messages
    data = packet["decoded"]
    assert data["country_code"] == 999 and data["beacon_id"] == sat.BEACON_ID
    assert data["self_test"] and data["variant"] == "test"
    assert ("bch2" in data) == long


@pytest.mark.parametrize("bad", [0, 55, 130])
def test_location_and_bch(tmp_path, bad):
    # User serial, 12 degrees 20 minutes north, 20 degrees 4 minutes west.
    bits = sat.beacon_message(True)
    bits[36:39] = [0, 1, 1]
    bits[85:106] = sat.bits_of(sat.crc(bits[24:85], 0b001101101100111100011, 21), 21)
    bits[106:132] = [int(x) for x in f"10{12:07b}01011{20:08b}0001"]
    bits[132:144] = sat.bits_of(sat.crc(bits[106:132], 0b010100111001, 12), 12)
    if bad:
        bits[bad] ^= 1
    phase = np.r_[np.zeros(3840), np.repeat(np.outer(2.0 * bits - 1, [1, -1]).ravel(), 30)]
    iq = np.pad(np.exp(1.1j * phase), (4800, 9000))
    batch = receive(tmp_path, iq)
    if bad:
        assert not batch.messages and not batch.positions
    else:
        (row,) = batch.positions
        assert row["latitude"] == pytest.approx(12 + 1 / 3)
        assert row["longitude"] == pytest.approx(-20 - 1 / 15)


@pytest.mark.parametrize("kind", ["down", "up", "narrow", "noise", "steady"])
def test_homing(tmp_path, kind):
    rng = np.random.default_rng(5)
    t = np.arange(96000) / 48000
    f = 1550 - (t * 3 % 1) * (400 if kind == "narrow" else 1200)
    if kind == "up":
        f = 1900 - f
    if kind == "steady":
        f[:] = 800
    iq = 1 + 0.8 * np.cos(2 * np.pi * np.cumsum(f) / 48000)
    if kind == "noise":
        iq = rng.normal(size=len(t))
    batch = receive(tmp_path, iq, "beacon-homing", 48000, 121500000)
    assert bool(batch.observations) == (kind == "down")
    assert not batch.messages and not batch.positions


@pytest.mark.parametrize("mode", ["rs41", "dfm", "m10", "m20"])
def test_radiosonde_complete_json(tmp_path, monkeypatch, mode):
    import json
    import sqlite3
    from contextlib import closing
    from subprocess import CompletedProcess

    from airsweeper import listen_sondes

    sample = {
        "id": "TEST",
        "type": mode.upper(),
        "frame": 1,
        "lat": 1.5,
        "lon": 2.25,
        "sats": 8,
        "temp": 0,
        "alt": 0,
        "aux": {"new_sensor": 0},
        "subframe": "sample",
    }
    second = dict(sample, frame=2, sats=0)
    stream = b"\n".join(
        json.dumps(x).encode() for x in [sample, second, dict(sample, encrypted=True)]
    )

    def run(args, **kwargs):
        assert "--json" in args and kwargs["input"].startswith(b"RIFF")
        return CompletedProcess(args, 0, stdout=stream)

    monkeypatch.setattr(listen_sondes.subprocess, "run", run)
    result = receive(tmp_path, np.zeros(48000), mode, 48000, 403000000)
    assert len(result.positions) == len(result.messages) == 1
    with closing(sqlite3.connect(tmp_path / "listen.db")) as db:
        saved = [
            json.loads(r[0])["decoded"]["telemetry"]
            for r in db.execute("select fields from messages order by id")
        ]
    assert saved == [sample, second]


@pytest.mark.parametrize("mode", ["orbcomm", "inmarsat-c"])
def test_network_packets(mode):
    from airsweeper.listen_space import signalling

    packet = bytearray(
        [0x65, 0, 0, 0, 0, 100] + [0] * 18 if mode == "orbcomm" else [0x7D, 1, 0, 5, 8] + [0] * 9
    )
    # Independently choose the two check octets to make both weighted sums zero.
    packet[-2] = (-sum((len(packet) - i - 1) * v for i, v in enumerate(packet))) % 256
    packet[-1] = (-sum(packet)) % 256
    frame = packet.ljust(600 if mode == "orbcomm" else 640, b"\x00")
    (item,) = signalling(frame, mode)
    assert item.get("frame", item.get("channel_hz")) == (5 if mode == "inmarsat-c" else 137250000)
    frame[3] ^= 1
    assert not list(signalling(frame, mode))
    assert not list(signalling(np.random.default_rng(1).bytes(len(frame) * 100), mode))


def test_satellite_telemetry_checks():
    from airsweeper.listen_space import telemetry
    from airsweeper.synth.hdlc import ax25

    raw = ax25("TEST1", "TEST2", 3, 240, b"TEST")
    check, packet = telemetry(raw, [["AX.25 G3RUH", 4800]])
    assert check and packet["text"] == "TEST"
    check, packet = telemetry(raw, [["AX.25", 1200], ["unverified", 1200]])
    assert not check and "frame_hex" not in packet


def test_broadcast_filter_and_errors(tmp_path, monkeypatch):
    import json

    from airsweeper import listen_space
    from airsweeper.listen_readers import ReaderError

    def external(args, work, data=None):
        if args[0] == "iridium-extractor":
            assert "--offline" in args
            return b"test"
        assert data == b"test" and args[args.index("--filter") + 1] == "IridiumBCMessage"
        return json.dumps(
            {
                "type": "IridiumBCMessage",
                "sv_id": 1,
                "beam_id": 3,
                "slot": 0,
                "timestamp": 100,
                "payload": "omitted",
            }
        ).encode()

    monkeypatch.setattr(listen_space, "_run", external)
    (packet,) = receive(tmp_path, np.zeros(200000), "iridium", 1000000, 1624500000).messages
    assert packet["decoded"] == {
        "type": "iridium",
        "variant": "IBC",
        "sv_id": 1,
        "beam_id": 3,
        "slot": 0,
    }
    monkeypatch.delenv("SATDUMP_PICTURES", raising=False)
    with pytest.raises(ReaderError, match="SATDUMP_PICTURES"):
        list(listen_space.read(np.zeros(100), 1000000, "lrpt"))


def test_satdump_requires_frames_for_images(tmp_path, monkeypatch):
    import base64

    from airsweeper import listen_space

    folder = tmp_path / "pictures"
    folder.mkdir(mode=0o700)
    monkeypatch.setenv("SATDUMP_PICTURES", str(folder))
    monkeypatch.delenv("SATDUMP_WEATHER", raising=False)
    image = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )

    data = np.random.default_rng(11).integers(0, 256, (12, 223))
    words = np.concatenate([data, sat.reed_solomon(data)], axis=1).astype("u1")
    marker = bytes.fromhex("1acffc1d")
    valid = b"".join(marker + frame.T.tobytes() for frame in words.reshape(3, 4, 255))
    png = image

    def external(args, work):
        (work / "scene.png").write_bytes(png)
        (work / "test.cadu").write_bytes(frames)

    monkeypatch.setattr(listen_space, "_run", external)
    for sample in ((marker + bytes(1020)) * 3, valid[:2048], valid[:-1] + bytes([valid[-1] ^ 1])):
        frames = sample
        (observation,) = listen_space.read(np.zeros(100), 1000000, "lrpt")
        assert not observation[1] and observation[2]["certainty"] == "measured"
        assert not list(folder.iterdir())
    frames = valid
    for damaged in (image[:24], image[:-12], image[:41] + bytes([image[41] ^ 1]) + image[42:]):
        png = damaged
        assert not list(listen_space.read(np.zeros(100), 1000000, "lrpt"))
        assert not list(folder.iterdir())
    png = image
    (row,) = receive(tmp_path, np.zeros(100), "lrpt", 1000000, 137100000).messages
    assert "Reed-Solomon" in row["check"]
    assert (folder / row["decoded"]["image"]).read_bytes() == image


@pytest.mark.parametrize("narrow", [False, True])
def test_usp_checked_inner_frame(tmp_path, monkeypatch, narrow):
    from airsweeper import listen_space
    from airsweeper.synth.hdlc import ax25

    raw = ax25("TEST1", "TEST2", 3, 240, b"TEST")
    calls = []

    def external(args, work, data=None):
        if args[0] != "gr_satellites":
            return b'[["USP",1200],["USP",9600]]'
        calls.append(args)
        path = work / "result.kiss"
        if narrow and len(calls) == 1:
            path.touch()
        else:
            path.write_bytes(b"\xc0\x00" + raw + b"\xc0")

    monkeypatch.setattr(listen_space, "_run", external)
    monkeypatch.setenv("SATELLITE_NORAD", "1")
    batch = receive(tmp_path, np.ones(64000), mode="sat-telemetry", rate=64000)
    (row,) = batch.messages
    assert row["check"] == "USP Reed-Solomon"
    assert row["decoded"]["framing"] == "USP"
    assert "speed" not in row["decoded"]
    assert len(calls) == 1 + narrow
    if narrow:
        assert calls[-1][-3:] == ["--deviation", "300", "--use_agc"]
    for payload, profile in (
        (b"short", [["USP", 1200]]),
        (raw, [["USP", 1200], ["AX.25", 9600]]),
    ):
        check, result = listen_space.telemetry(payload, profile)
        assert not check and "frame_hex" not in result
