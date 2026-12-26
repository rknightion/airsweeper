"""Feed a generated channel directly to the same decoder and private writer as listen."""

from __future__ import annotations

import json
from datetime import datetime

import numpy as np
import pytest

from airsweeper import listen_store
from airsweeper.listen import Batch, decode_channel
from airsweeper.listen.bank import RATE
from airsweeper.listen.recordings import Cut
from airsweeper.synth import fourfsk, generators, telemetry, trunking
from airsweeper.synth.scene import Placement, mix
from tests.test_listen import _tool

pytest_plugins = ("tests.test_listen",)

HZ = 440_000_000


@pytest.fixture
def cut(tmp_path):
    # Sample zero has already been shifted to the start of this interval.
    start = datetime.fromisoformat("2026-01-01T02:00:04+02:00")
    return Cut(
        tmp_path / "absent.sigmf-data", start, 96000, HZ, 96000, "ci8", 128, 384000, None, ()
    )


def test_channel_calls_and_retry(programs, cut, monkeypatch):
    iq = fourfsk.make_dmr_base(np.random.default_rng(2), 2)
    iq.flags.writeable = False
    work = programs / "stage"
    work.mkdir(mode=0o700)
    with monkeypatch.context() as tools:
        bad = programs / "bad"
        bad.mkdir()
        _tool(bad, "dsd-fme", "raise SystemExit(3)")
        tools.setenv("PATH", str(bad))
        failed = decode_channel(cut, HZ, iq, work=work)
    assert failed.retry and failed.calls[0]["status"] == "failed" and not list(work.iterdir())
    batch = decode_channel(cut, HZ, iq, "dmr", work=work, previous=failed)
    assert not batch.retry
    assert {r["status"] for r in batch.calls} == {"audio", "encrypted-skip"}
    assert all(r["utc"].startswith("2026-01-01T00:00:04") for r in batch.calls)
    (audio,) = work.iterdir()
    assert audio.suffix == ".mp3" and audio.stat().st_mode & 0o077 == 0
    assert [r["file"] for r in batch.calls if not r["encrypted"]] == [audio.name]
    assert decode_channel(cut, HZ, iq, work=work, previous=batch) == Batch()
    assert not decode_channel(cut, HZ, iq, work=work, previous=batch, upgrade=True).calls
    assert list(work.iterdir()) == [audio]
    with listen_store.run(programs / "listen.db", {}) as store:
        for _ in range(2):
            listen_store.save_batch(store, work, {"path": str(cut.data)}, "one", vars(batch))
        db, _ = store
        assert tuple(
            db.execute("SELECT count(*), count(mp3), sum(encrypted) FROM calls").fetchone()
        ) == (2, 1, 1)
    assert not cut.data.exists()


@pytest.mark.parametrize("mode", ["mpt", "telemetry-4fsk", "aprs"])
def test_checked_data_to_store(tmp_path, cut, mode):
    rng = np.random.default_rng(9)
    if mode == "aprs":
        iq = mix([Placement(generators()["aprs"], HZ, 30)], HZ, RATE, 12, rng)
    else:
        iq = (trunking.make_mpt1327 if mode == "mpt" else telemetry.four_level)(rng, 3)
    batch = decode_channel(cut, HZ, iq, mode, work=tmp_path)
    rows = batch.positions if mode == "aprs" else batch.messages
    assert rows and not batch.calls and not list(tmp_path.iterdir())
    if mode == "aprs":
        assert len(batch.positions) == 7
    with listen_store.run(tmp_path / "listen.db", {}) as store:
        for _ in range(2):
            listen_store.save_batch(store, tmp_path, {"path": str(cut.data)}, "one", vars(batch))
        db, _ = store
        assert db.execute("SELECT count(*) FROM messages WHERE passed=1").fetchone()[0] == len(rows)
        assert db.execute("SELECT count(*) FROM positions").fetchone()[0] == len(batch.positions)


def test_empty_or_wrong_channel(tmp_path, cut):
    iq = mix([], HZ, RATE, 1, np.random.default_rng(2))
    for channel in (iq[:0], iq[:10], iq):
        assert decode_channel(cut, HZ, channel, work=tmp_path) == Batch()
    with pytest.raises(ValueError, match="complex64"):
        decode_channel(cut, HZ, iq.reshape(2, -1), work=tmp_path)
    with pytest.raises(ValueError, match="mode"):
        decode_channel(cut, HZ, iq, "wrong", work=tmp_path)
    public = tmp_path / "public"
    public.mkdir()
    public.chmod(0o755)
    with pytest.raises(ValueError, match="private"):
        decode_channel(cut, HZ, iq, work=public)


@pytest.mark.parametrize("mode", ["ax25", "pocsag"])
def test_overlapping_packet_cuts(tmp_path, cut, mode, monkeypatch):
    from dataclasses import replace
    from datetime import timedelta

    from airsweeper import listen_fields
    from airsweeper.synth.hdlc import ax25_1200

    iq = ax25_1200(np.random.default_rng(1), 12)
    if mode == "pocsag":
        # Deliberately vary the order and omit one sibling at the same time.
        def events(samples, rate, reader):
            left = (samples.ctypes.data - iq.ctypes.data) // iq.itemsize
            events = [(1, 1), (5, 2), (5, 3), (5, 3), (10, 4)]
            for at, address in events[::-1] if left else events:
                if left and address == 2:
                    continue
                if left <= at * rate < left + samples.size:
                    yield (
                        at - left / rate,
                        "BCH",
                        {
                            "address": address,
                            "text": "example",
                            "speed": 512,
                            "function": 3,
                            "time_window_s": 1,
                        },
                    )

        monkeypatch.setattr(listen_fields, "packets", events)
    with listen_store.run(tmp_path / "listen.db", {}) as (db, run):
        for begin, end in ((0, 12), (0, 9), (3, 12)):
            section = replace(
                cut, first=cut.first + begin * cut.rate, start=cut.start + timedelta(seconds=begin)
            )
            batch = decode_channel(section, HZ, iq[begin * RATE : end * RATE], mode, work=tmp_path)
            assert batch.messages
            listen_store.write(
                db, run, tmp_path, [("messages", r) for r in batch.messages], cut.recording()
            )
            keys = {r[0] for r in db.execute("select event_key from messages")}
            if begin == 0 and end == 12:
                expected = keys
                assert len(keys) == (5 if mode == "pocsag" else len(batch.messages))
            else:
                assert keys == expected


@pytest.mark.parametrize("save_data", [False, True])
def test_dmr_audio_and_checked_data_share_one_cut(programs, save_data):
    from airsweeper import cli
    from airsweeper.synth.dmr_data import signalling_call
    from airsweeper.synth.scene import write_scene

    # The voice reader has a slot but no identifiers. The checked header supplies them.
    _tool(
        programs,
        "dsd-fme",
        """import wave
from pathlib import Path
Path("calls").mkdir()
Path("events").touch()
print("SLOT 1 TGT=0 SRC=0 Group Call")
with wave.open("calls/20010101_000000_TGT_0_SRC_0.wav","wb") as wav:
    wav.setparams((1,2,8000,0,"NONE",""))
    wav.writeframes(bytes(16000))
""",
    )
    _tool(
        programs,
        "ffmpeg",
        'import sys\nfrom pathlib import Path\nPath(sys.argv[-1]).write_bytes(b"encoded")',
    )
    x = signalling_call(np.random.default_rng(5))
    write_scene(programs / "recordings", "dmr", x, HZ, RATE)
    out = programs / "saved"
    db = out / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        "dmr",
        "--data",
        str(programs),
        "--out",
        str(out),
        "--database",
        str(db),
    ]
    if save_data:
        args.append("--save-data")
    for _ in range(2):
        assert cli.main(args) == 0
    with listen_store.run(db, {}) as store:
        conn, _ = store
        [(mp3, slot, source, dest, fields)] = conn.execute(
            "select mp3,slot,source,destination,fields from calls"
        )
        assert mp3 == str(next(out.glob("*.mp3")))
        assert (slot, source, dest) == (1, str(fourfsk.SOURCE), str(fourfsk.TALKGROUP))
        row = json.loads(fields)
        assert row["colour"] == 5 and row["group"] is True
        assert row["parties"][1]["scheme"] == "dmr-group"
        assert conn.execute("select count(*) from positions").fetchone()[0] == int(save_data)
        assert conn.execute(
            "select count(*) from messages where text='samplecall' and passed=1"
        ).fetchone()[0] == int(save_data)


def test_dmr_link_does_not_name_the_next_call_on_the_same_slot(tmp_path, cut, monkeypatch):
    from airsweeper import listen
    from airsweeper.listen.decoder import Call
    from airsweeper.synth.dmr_data import signalling_call

    iq = signalling_call(np.random.default_rng(5))
    named = Call(None, 0, 0.5, 1, str(fourfsk.TALKGROUP), str(fourfsk.SOURCE), "CC 05")
    unknown = Call(None, RATE // 2, 0.5, slot=1)
    monkeypatch.setattr(listen, "decode", lambda *_: ([named, unknown], []))
    batch = decode_channel(cut, HZ, iq, "dmr", work=tmp_path)
    first, second = batch.calls
    assert first["source"] == named.source and first["destination"] == named.talkgroup
    assert not second["source"] and not second["destination"]
    assert second["group"] is None and not second.get("parties")


@pytest.mark.parametrize("mode", ["auto", "dmr"])
@pytest.mark.parametrize("database", [True, False])
def test_dmr_window_without_link_keeps_audio(programs, cut, mode, database):
    from airsweeper.synth.dmr_data import signalling_call

    # A diagnostic about a failed check is not an encryption indication.
    decoder = programs / "dsd-fme"
    decoder.write_text(decoder.read_text().replace("Group Call", "Group Call CRC ERR Encrypted"))
    # Remove the only LC header. Voice sync and alias fragments survive the cut.
    iq = signalling_call(np.random.default_rng(5), private=True)[int(0.12 * RATE) :]
    work = programs / "window"
    work.mkdir(mode=0o700)
    batch = decode_channel(cut, HZ, iq, mode, work=work, database=database)
    assert not batch.retry
    assert {c["status"] for c in batch.calls} == {"audio", "encrypted-skip"}
    row = next(c for c in batch.calls if c["status"] == "audio")
    assert row["encrypted"] is None and row["slot"] == 1
    assert "privacy" not in row and "privacy_reason" not in row
    assert list(work.iterdir()) == [work / row["file"]]
    assert row["file"].endswith(".mp3")
    skipped = next(c for c in batch.calls if c["encrypted"])
    assert not skipped["file"] and skipped["sample_offset"] >= cut.first
    if database:
        with listen_store.run(programs / "listen.db", {}) as store:
            listen_store.save_batch(store, work, {"path": str(cut.data)}, "one", vars(batch))
            [(fields, mp3)] = store[0].execute(
                "select fields, mp3 from calls where encrypted=0 and mp3 is not null"
            )
            assert json.loads(fields)["encrypted"] is None and mp3 == str(work / row["file"])
            assert (
                store[0]
                .execute("select count(*) from calls where encrypted=1 and mp3 is null")
                .fetchone()[0]
                == 1
            )


@pytest.mark.parametrize("anonymous", [True, False])
def test_encrypted_link_without_decoder_audio_keeps_call_metadata(
    tmp_path, cut, monkeypatch, anonymous
):
    from airsweeper import listen
    from airsweeper.synth.dmr_data import signalling_call

    iq = signalling_call(np.random.default_rng(5), private=True)
    calls = [listen.Call(None, 0, 0.5, encrypted=True)] if anonymous else []
    monkeypatch.setattr(listen, "decode", lambda *_: (calls, []))
    batch = decode_channel(cut, HZ, iq, "dmr", work=tmp_path)
    [row] = [c for c in batch.calls if c["source"]]
    assert len(batch.calls) == 1 + int(anonymous)
    assert row["encrypted"] is True and row["status"] == "encrypted-skip" and not row["file"]
    assert row["source"] == str(fourfsk.SOURCE) and row["destination"] == str(fourfsk.TALKGROUP)
    assert row["group"] is True and row["slot"] == 1 and row["colour"] == fourfsk.COLOUR
    assert row["seconds"] > 0 and row["sample_offset"] >= cut.first


@pytest.mark.parametrize(
    "starts,slots,at,signal,expected",
    [
        ((0, 6), (1, 1), 6.1, "link", [False, True]),
        ((0, 6), (1, 1), 0.1, "embedded", [True, False]),
        ((0, 0), (1, 2), 0.1, "header", [True, False]),
        ((0, 6), (1, 1), 5.88, "header", [False, True]),
        ((0, 6), (1, 1), 5.87, "header", [False, False]),
        ((0, 6), (1, 1), 0.1, "other", [False, False]),
        ((0, 6), (1, 1), 3, "header", [False, False]),
        ((0, 1), (1, 1), 1, "header", [False, False]),
        ((0, 0), (1, 2), 0.1, "slotless", [False, False]),
    ],
)
def test_dmr_encryption_belongs_to_one_call(
    programs, cut, monkeypatch, starts, slots, at, signal, expected
):
    from airsweeper import listen, listen_dmr
    from airsweeper.listen.sync import Transmission
    from airsweeper.synth.dmr_data import signalling_call

    _, check, link = listen_dmr.read(signalling_call(np.random.default_rng(5)), RATE)[0][0]
    rows = [(s + 0.2, check, dict(link, slot=k)) for s, k in zip(starts, slots, strict=True)]
    if signal == "link":
        rows.append((at, check, dict(link, protected=True)))
    elif signal == "other":
        rows.append((at, check, dict(link, protected=True, source=3)))
    elif signal != "embedded":
        rows.append(
            (
                at,
                "CRC-16",
                {
                    "type": "privacy header",
                    "protected": True,
                    "slot": None if signal == "slotless" else 1,
                },
            )
        )

    def read(iq, rate, *, privacy):
        if signal == "embedded":
            privacy.append(
                (at, {"type": "privacy header", "protected": True, "slot": 1, "colour": 5})
            )
        return rows, (len(rows), 0)

    tx = Transmission(0, 8 * RATE, 0, "dmr")
    monkeypatch.setattr(listen_dmr, "read", read)
    monkeypatch.setattr(listen, "transmissions", lambda *_: [tx])
    calls = [
        listen.Call(
            programs / f"{i}_SRC_1234567.wav",
            s * RATE,
            1,
            k,
            str(link["destination"]),
            str(link["source"]),
        )
        for i, (s, k) in enumerate(zip(starts, slots, strict=True))
    ]
    monkeypatch.setattr(listen, "decode", lambda *_: (calls, []))
    work = programs / "out"
    work.mkdir(mode=0o700)
    batch = decode_channel(cut, HZ, np.zeros(tx.stop, dtype="c8"), "dmr", work=work)
    assert not batch.retry
    assert [bool(c["file"]) for c in batch.calls[:2]] == [not v for v in expected]
    assert [c["encrypted"] for c in batch.calls[:2]] == expected
    if not any(expected):
        [orphan] = batch.calls[2:]
        assert orphan["encrypted"] and not orphan["file"]
        assert orphan["sample_offset"] == cut.first + round(at * cut.rate)
    else:
        assert len(batch.calls) == 2


def test_untimed_decoder_event_cannot_block_two_wavs_for_one_pair(tmp_path):
    import wave

    from airsweeper.listen.decoder import Dsd
    from airsweeper.listen.sync import Transmission

    (tmp_path / "calls").mkdir()
    for n in (1, 2):
        with wave.open(str(tmp_path / f"calls/{n}_TGT_1_SRC_2.wav"), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", ""))
            wav.writeframes(bytes(16000))
    (tmp_path / "diagnostics").write_text("SLOT 1 TGT=1 SRC=2")
    (tmp_path / "events").write_text("TGT: 1; SRC: 2; ENC;")
    calls, _ = Dsd().read(tmp_path, Transmission(0, 8 * RATE, 0, "dmr"))
    assert sum(call.wav is not None for call in calls) == 2
    [event] = [call for call in calls if call.encrypted]
    assert event.wav is None and event.source == "2" and event.talkgroup == "1"


@pytest.mark.parametrize("slot", [1, 2])
def test_decoder_event_keeps_its_own_slot_and_colour(tmp_path, slot):
    import wave

    from airsweeper.listen.decoder import Dsd
    from airsweeper.listen.sync import Transmission

    (tmp_path / "calls").mkdir()
    with wave.open(str(tmp_path / "calls/1_TGT_1_SRC_2.wav"), "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", ""))
        wav.writeframes(bytes(16000))
    (tmp_path / "diagnostics").write_text("SLOT 1 TGT=1 SRC=2")
    (tmp_path / "events").write_text(
        f"TGT: 1; SRC: 2; CC: 06; ENC; Slot {slot}; \nTGT: 1; SRC: 2; CC: 05; Slot 1; \n"
    )
    calls, _ = Dsd().read(tmp_path, Transmission(0, 8 * RATE, 0, "dmr"))
    voice, event = calls
    assert voice.wav and voice.slot == 1 and not voice.encrypted
    assert voice.code == ("CC 05" if slot == 2 else "")
    assert event.encrypted and event.code == "CC 06" and event.slot == slot


@pytest.mark.parametrize("timeouts", [1, 2])
def test_dmr_timeout_retries_once_without_partial_audio(programs, cut, monkeypatch, timeouts):
    import subprocess

    from airsweeper.listen import decoder

    iq = fourfsk.make_dmr_base(np.random.default_rng(2), 2)
    work = programs / "stage"
    work.mkdir(mode=0o700)
    run = decoder.run_program
    inputs = []

    def invoke(command, **kwargs):
        if command[0] == "dsd-fme":
            folder = kwargs["cwd"]
            inputs.append((folder / "input.wav").read_bytes())
            assert not (folder / "calls").exists()
            if len(inputs) <= timeouts:
                (folder / "calls").mkdir()
                (folder / "calls" / "partial.wav").write_bytes(b"unfinished")
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return run(command, **kwargs)

    monkeypatch.setenv("PATH", str(programs))
    monkeypatch.setattr(decoder, "run_program", invoke)
    result = decode_channel(cut, HZ, iq, "dmr", work=work, codec="wav")
    assert len(inputs) == 2
    assert inputs[0] == inputs[1]
    if timeouts == 2:
        assert result.retry and not list(work.iterdir())
        assert [row["status"] for row in result.calls] == ["failed"]
    else:
        assert not result.retry
        assert {row["status"] for row in result.calls} == {"audio", "encrypted-skip"}
        (audio,) = work.iterdir()
        assert audio.read_bytes().startswith(b"RIFF")
