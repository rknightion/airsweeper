"""A protected voice call retains metadata and cannot silence another call."""

import json

import numpy as np
import pytest

from airsweeper import listen_store
from airsweeper.harvest import events
from airsweeper.listen import decode_channel
from airsweeper.listen.bank import RATE
from airsweeper.listen.recordings import Cut, utc
from airsweeper.synth import trunking
from tests.test_listen import MODES, _tool

pytest_plugins = ("tests.test_listen",)
HZ = 440_000_000


@pytest.fixture
def cut(tmp_path):
    return Cut(
        tmp_path / "sample", utc("2026-01-01T00:00:00Z"), RATE, HZ, RATE, "ci8", 128, 0, None, ()
    )


def test_protected_ptt_to_store(tmp_path, cut):
    iq = trunking.tdma(mac=bytes.fromhex("20 000000000000000000 84 0001 000021 0007"))
    batch = decode_channel(cut, HZ, iq, "p25-data", work=tmp_path)
    with listen_store.run(tmp_path / "listen.db", {}) as store:
        listen_store.save_batch(store, tmp_path, {"path": str(cut.data)}, "one", vars(batch))
        rows = store[0].execute("SELECT fields,raw FROM messages WHERE frame_type='mac'").fetchall()
        assert len(rows) == 12
        for fields, raw in rows:
            info = json.loads(fields)["decoded"]
            assert info["encrypted"] and info["payload_skipped"] and raw is None
            assert (info["algorithm"], info["key_id"], info["source"], info["talkgroup"]) == (
                132,
                1,
                33,
                7,
            )
            assert {p["role"] for p in info["parties"]} == {"sender", "group"}


@pytest.mark.parametrize(
    "mode", ["p25-1", "p25-2", "dstar", "m17", "nxdn48", "nxdn96", "dpmr", "ysf"]
)
def test_one_encrypted_call_keeps_other_audio(programs, cut, monkeypatch, mode):
    monkeypatch.setenv("PATH", str(programs))
    _tool(
        programs,
        "dsd-fme",
        """import wave
from pathlib import Path
print("Encrypted frame")
Path("events").write_text("TGT: 4; SRC: 3; ENC;")
Path("calls").mkdir()
with wave.open("input.wav","rb") as source, wave.open("calls/test_TGT_2_SRC_1.wav","wb") as target:
    target.setparams((1,2,8000,0,"NONE",""))
    target.writeframes(source.readframes(8000))
""",
    )
    iq = MODES[mode](np.random.default_rng(3), 2)
    stage = programs / "stage"
    stage.mkdir(mode=0o700)
    batch = decode_channel(cut, HZ, iq, mode, work=stage)
    assert not batch.retry
    with listen_store.run(programs / "listen.db", {}) as store:
        listen_store.save_batch(store, stage, {"path": str(cut.data)}, "one", vars(batch))
        result = (
            store[0]
            .execute(
                "SELECT source,destination,encrypted,mp3 IS NOT NULL FROM calls ORDER BY source"
            )
            .fetchall()
        )
        assert [tuple(row) for row in result] == [("1", "2", 0, 1), ("3", "4", 1, 0)]


@pytest.mark.parametrize("pcm", [False, True])
def test_harvest_keeps_encrypted_metadata(tmp_path, monkeypatch, pcm):
    from airsweeper import listen
    from airsweeper.channel import Channel
    from airsweeper.model import Candidate, Span
    from airsweeper.sigmf import Meta

    meta = Meta("demo", "cf32_le", RATE, HZ, RATE, "2026-01-01T00:00:00Z", "demo")
    spans = (Span(0, 1),)
    channel = Channel(
        Candidate(HZ, HZ - 5000, HZ + 5000, HZ, 10, 0, 1, spans),
        RATE,
        np.zeros(RATE, "c8"),
        spans,
        0,
    )
    row = {
        "status": "encrypted-skip",
        "encrypted": True,
        "file": "",
        "source": "7",
        "mode": "p25",
        "utc": meta.start,
        "frequency_hz": HZ,
    }
    monkeypatch.setattr(listen, "decode_channel", lambda *a, **kw: listen.Batch(calls=[row]))
    (event,) = events.voice(meta, channel, "p25-1", tmp_path, tmp_path / "demo", pcm=pcm)
    assert event[0] == "calls" and event[1]["source"] == "7"
    assert event[1]["encrypted"] and not event[1]["file"]


def test_encrypted_call_reaches_harvest_store(tmp_path, monkeypatch):
    from airsweeper import listen
    from airsweeper.harvest import decode, parse, store
    from tests.helpers import record

    meta, reader = record(tmp_path, [], seconds=1, centre_hz=HZ, rate_hz=200000)
    reader.close()
    path = (tmp_path / meta.file).with_suffix(".sigmf-meta")

    def protected(cut, hz, iq, mode, **kwargs):
        return listen.Batch(
            calls=[
                {
                    "utc": cut.start.isoformat(),
                    "frequency_hz": hz,
                    "mode": "p25",
                    "status": "encrypted-skip",
                    "seconds": 0.5,
                    "source": "33",
                    "destination": "7",
                    "encrypted": True,
                    "file": "",
                }
            ]
        )

    monkeypatch.setattr(listen, "decode_channel", protected)
    dest = tmp_path / "out"
    with store.connect(dest, {}) as (db, ident):
        name = "listen-p25-1"
        plan = parse([f"{HZ + 31000}:15000:{name}"])
        job = store.claim(db, path, plan, 0, False, False, dest, True, False, (name,), 1000000)
        assert job
        result = decode.scan(job, None)
        assert not result[1]
        store.finish(db, ident, job, *result)
        assert [
            tuple(row) for row in db.execute("select source,destination,encrypted,mp3 from calls")
        ] == [("33", "7", 1, None)]


@pytest.mark.parametrize("algorithms", [(0x84, 0x80), (0x80, 0x84)])
def test_adjacent_p25_calls_do_not_share_privacy(algorithms):
    from airsweeper.listen.sync import transmissions
    from airsweeper.synth.fourfsk import make_p25_1

    rng = np.random.default_rng(7)
    iq = np.concatenate([make_p25_1(rng, 4, algorithm) for algorithm in algorithms])
    calls = list(transmissions(iq, "p25-1"))
    assert [c.encrypted for c in calls] == [a != 0x80 for a in algorithms]
    assert calls[0].stop == calls[1].first


@pytest.mark.parametrize("states", [(True, False), (False, True)])
def test_adjacent_m17_calls_do_not_share_privacy(monkeypatch, states):
    from airsweeper.listen.sync import transmissions
    from airsweeper.synth import fourfsk as synth

    rng = np.random.default_rng(17)
    setup = synth.m17_setup()
    parts = []
    for encrypted in states:
        bits = setup.copy()
        bits[108] = encrypted
        bits[-16:] = synth.bits_of(synth.crc(bits[:-16], 0x5935, 16, 0xFFFF), 16)
        monkeypatch.setattr(synth, "m17_setup", lambda bits=bits: bits)
        parts.append(synth.make_m17(rng, 1.3))
    calls = list(transmissions(np.concatenate(parts), "m17"))
    assert [c.encrypted for c in calls] == list(states)
    assert calls[0].stop == calls[1].first


def test_untimed_event_cannot_silence_repeated_pair_or_drop_checked_data(tmp_path):
    import wave

    from airsweeper.listen.decoder import Dsd
    from airsweeper.listen.sync import Transmission
    from airsweeper.synth.hdlc import fcs

    body = "TEST1>TEST2:!0000.00N/00000.00E>"
    check = int.from_bytes(fcs(body.encode() + b"\r"), "little")
    (tmp_path / "diagnostics").write_text(f"DATA: $$CRC{check:04X},{body}\n")
    (tmp_path / "events").write_text("TGT: 2; SRC: 1; ENC;")
    (tmp_path / "calls").mkdir()
    for index in range(2):
        with wave.open(str(tmp_path / "calls" / f"{index}_TGT_2_SRC_1.wav"), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(bytes(8000))
    calls, fixes = Dsd().read(tmp_path, Transmission(0, RATE, 0, "dstar"))
    assert [call.wav is not None for call in calls] == [True, True, False]
    assert calls[-1].encrypted and calls[-1].source == "1"
    assert [fix.protocol for fix in fixes] == ["dstar-dprs"]


def test_overlapping_p25_probe_with_only_one_ldu2():
    from airsweeper.listen.sync import recognise, transmissions
    from airsweeper.synth.fourfsk import make_p25_1

    iq = make_p25_1(np.random.default_rng(42), 4, 0x84)
    # The carrier continues after voice. The probe starting at two seconds
    # sees two valid NIDs but only one LDU2, too little to state privacy.
    iq[5 * RATE // 2 :] = 1
    (tail,) = recognise(iq[2 * RATE :], "p25-1")
    assert tail.checked and tail.encrypted is None
    assert [call.encrypted for call in transmissions(iq, "p25-1")] == [True]


def test_p25_partial_call_in_mixed_probe_keeps_unknown():
    from airsweeper.listen.sync import recognise
    from airsweeper.synth.fourfsk import make_p25_1

    rng = np.random.default_rng(42)
    iq = np.concatenate((make_p25_1(rng, 2, 0x84), make_p25_1(rng, 0.5)))
    assert [grid.encrypted for grid in recognise(iq, "p25-1")] == [True, None]


def test_m17_unknown_without_valid_link_setup(monkeypatch):
    from airsweeper.listen.sync import transmissions
    from airsweeper.synth import fourfsk as synth

    bad = synth.m17_setup()
    bad[-1] ^= 1
    monkeypatch.setattr(synth, "m17_setup", lambda: bad)
    iq = synth.make_m17(np.random.default_rng(17), 2)
    assert [call.encrypted for call in transmissions(iq, "m17")] == [None]


@pytest.mark.parametrize("mode", ["m17", "p25-1"])
@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ((None, None), [None]),
        ((None, True), [True]),
        ((None, False), [False]),
        ((True, None), [True]),
        ((False, None), [False]),
        ((True, None, False), [True, False]),
        ((False, None, True), [False, True]),
    ],
)
def test_only_explicit_opposites_split_runs(monkeypatch, mode, states, expected):
    from airsweeper.listen import sync

    def recognise(iq, mode, at):
        return [sync.Grid(mode, at, at + len(iq) - 1, True, 1, states[at // (2 * RATE)])]

    monkeypatch.setattr(sync, "recognise", recognise)
    iq = np.ones(2 * len(states) * RATE, "c8")
    calls = list(sync.transmissions(iq, mode))
    assert [call.encrypted for call in calls] == expected
    if len(expected) == 2:
        assert calls[0].stop == calls[1].first == 4 * RATE
