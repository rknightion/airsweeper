"""Untimed DSD events through harvest and SQLite, using noise and file markers."""

import json
import wave
from pathlib import Path

import numpy as np
import pytest

from airsweeper import listen, listen_store
from airsweeper.channel import Channel
from airsweeper.harvest import events
from airsweeper.harvest.calls import Calls
from airsweeper.listen import decoder, frames
from airsweeper.listen.bank import RATE
from airsweeper.listen.sync import Transmission
from airsweeper.model import Candidate, Span
from airsweeper.sigmf import Meta
from airsweeper.synth.scene import mix

HZ = 440_000_000


@pytest.mark.parametrize("mode", ["dmr", "nxdn48"])
@pytest.mark.parametrize("verdict", ["ambiguous", "unique", "late", "both"])
def test_untimed_event(tmp_path, monkeypatch, mode, verdict):
    meta = Meta("demo", "cf32_le", RATE, HZ, 2 * RATE, "2026-01-01T00:00:00Z", "demo")
    spans = (Span(0, 2),)
    iq = mix([], HZ, RATE, 2, np.random.default_rng(1))
    channel = Channel(Candidate(HZ, HZ - 5000, HZ + 5000, HZ, 10, 0, 1, spans), RATE, iq, spans, 0)
    monkeypatch.setattr(
        listen, "transmissions", lambda iq, mode: [Transmission(0, len(iq), 0, mode)]
    )
    indication = "TGT: 2; SRC: 1; ENC;"
    repeated = verdict == "ambiguous"

    def markers(command, folder, seconds):
        (folder / "diagnostics").touch()
        (folder / "events").write_text(indication)
        (folder / "calls").mkdir()
        for n, source in enumerate((1, 1 if repeated else 3), 1):
            wav = folder / "calls" / f"{n}_TGT_2_SRC_{source}.wav"
            with wave.open(str(wav), "wb") as out:
                out.setparams((1, 2, 8000, 0, "NONE", ""))
                out.writeframes(bytes(16000))
            journal = folder / ".voice" / str(wav.stat().st_ino)
            journal.write_bytes(f"{n:08x}".encode() + b"\x01" + bytes([n]) * 9 * 50)

    ticks = []

    def encode(command, folder, seconds):
        with wave.open(command[command.index("-i") + 1], "rb") as raw:
            ticks.append(raw.getnframes())
        (folder / command[-1]).write_bytes(b"marker")

    monkeypatch.setattr(decoder, "run", markers)
    monkeypatch.setattr(listen, "run", encode)
    path = tmp_path / meta.file
    batch = list(events.voice(meta, channel, mode, tmp_path, path, pcm=True))
    first = batch
    if verdict in ("late", "both"):
        # A later read resolves the first call at the same onset.
        repeated = verdict == "both"
        if not repeated:
            indication = ""
        first = list(events.voice(meta, channel, mode, tmp_path, path, pcm=True))
    if repeated:
        assert [row["encrypted"] for _, row in first] == [None, None, True]
    calls = Calls(meta, tmp_path)
    rows = calls.feed(first, 0, RATE // 2)
    rows.extend(calls.feed(batch, RATE // 2, 2 * RATE))
    calls.finish()
    ambiguous = verdict == "ambiguous"
    assert sum(ticks) == (16000 if ambiguous else 8000)
    assert len(rows) == (3 if verdict == "both" else 2)
    with listen_store.run(tmp_path / "listen.db", {}) as (db, run):
        # Replacing overlapping intervals must keep both event identities.
        keys = None
        for stop in (2 * RATE, RATE + 1):
            listen_store.replace(
                db,
                run,
                tmp_path / "audio",
                rows,
                {"path": str(path)},
                frequency_hz=HZ,
                decoder=f"listen-{mode}",
                generation=1,
                stop=stop,
            )
            audio, *skips = db.execute(
                "SELECT event_key,source,encrypted,mp3,fields FROM calls ORDER BY encrypted"
            ).fetchall()
            current = {audio[0], *(row[0] for row in skips)}
            assert len(current) == len(rows)
            if keys is not None:
                assert keys == current
            keys = current
            for skip in skips:
                assert tuple(skip[1:4]) == ("1", 1, None)
            expected = (
                {"range", "onset"} if verdict == "both" else {"range" if ambiguous else "onset"}
            )
            assert {json.loads(row[4])["time_basis"] for row in skips} == expected
            assert audio[1] == ("1" if ambiguous else "3")
            assert json.loads(audio[4])["encrypted"] is None
            assert [f.bits[0] for f in frames.read(Path(audio[3]))] == (
                [1] * 50 if ambiguous else []
            ) + [2] * 50
