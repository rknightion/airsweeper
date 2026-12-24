"""Offline decoder selection, without a radio or external decoder."""

from pathlib import Path

import pytest

from airsweeper.listen.decoder import Dsd


@pytest.mark.parametrize(
    "mode", ["dmr", "dpmr", "nxdn48", "nxdn96", "p25-1", "p25-2", "dstar", "x2-tdma", "ysf"]
)
def test_neo_preserves_fme_arguments(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("PATH", str(tmp_path))
    original = Dsd().command(mode, Path("input.wav"))
    assert original[0] == "dsd-fme"
    binary = tmp_path / "dsd-fme-neo"
    binary.touch(mode=0o700)
    assert Dsd().command(mode, Path("input.wav")) == ["dsd-fme-neo", *original[1:]]
    assert Dsd.program("m17") == "dsd-fme"
    (tmp_path / "dsd-neo").touch(mode=0o700)
    assert Dsd.program("ysf") == "dsd-neo"


def test_records_survive_trim_and_join(tmp_path):
    import wave

    from airsweeper.listen import frames

    wav = tmp_path / "part.wav"
    with wave.open(str(wav), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", ""))
        stream.writeframes(bytes(640))
    first = bytes([1, 2]) + b"\xaa" * 6 + b"\x80"
    second = bytes(9)
    frames.append_pcm(wav, frames.HEADER.pack(1, 0, 320) + first + second)
    a = frames.segment(wav, 50, 150)
    b = frames.segment(wav, 200, 120)
    mp3 = tmp_path / "test.mp3"
    audio = bytes(range(256))
    mp3.write_bytes(b"ID3\x04\0\0\0\0\0\x0a" + bytes(10) + audio)
    frames.attach(mp3, a + b)
    assert mp3.read_bytes().endswith(bytes(10) + audio)
    assert list(frames.read(mp3)) == [
        frames.Frame(2450, 0, 50, 110, 1, 2, first[2:]),
        frames.Frame(2450, 110, 0, 40, 0, 0, second[2:]),
        frames.Frame(2450, 150, 40, 120, 0, 0, second[2:]),
    ]


def test_private_journal_tracks_wav_rename_and_rejects_lost_records(tmp_path):
    from airsweeper.listen import frames

    (tmp_path / "calls").mkdir()
    (tmp_path / ".voice").mkdir()
    wav = tmp_path / "calls" / "temp"
    wav.touch()
    journal = tmp_path / ".voice" / str(wav.stat().st_ino)
    journal.write_bytes(b"0000000a\x03" + bytes([2, 4]) + bytes(11))
    final = wav.rename(wav.with_suffix(".wav"))
    assert frames.order(final) == 10
    assert list(frames.records(frames.capture(final, 160))) == [
        frames.Frame(4400, 0, 0, 160, 2, 4, bytes(11))
    ]
    with pytest.raises(ValueError, match="do not match"):
        frames.capture(final, 320)


def test_fusion_requires_a_match_for_every_frame():
    from airsweeper.listen import frames

    log = " AMBE 00000000000080 err = [1] [2] \n IMBE " + "00" * 11 + " err = [0] [0] "
    assert frames.fusion(log, [160]) == []
    assert frames.fusion(log, [320]) == []
    a, b = frames.fusion(log, [160, 160])
    assert [r.rate for r in frames.records(a + b)] == [2450, 4400]
    assert next(frames.records(a)).bits == bytes(6) + b"\x80"


@pytest.mark.parametrize("verdict", [False, True, None])
def test_archive_follows_dmr_audio_verdict(tmp_path, monkeypatch, verdict):
    from datetime import UTC, datetime

    from airsweeper import listen
    from airsweeper.listen import frames
    from airsweeper.listen.decoder import Call

    def encode(command, folder, seconds):
        (folder / command[-1]).write_bytes(b"audio")

    monkeypatch.setattr(listen, "run", encode)
    data = frames.HEADER.pack(2, 0, 160) + bytes(9)
    call = Call(tmp_path / "speech.wav", 0, 0.02, encrypted=verdict, frames=data)
    name = listen._encode(tmp_path, call, datetime(2025, 1, 1, tzinfo=UTC), 1, "dmr", "mp3", 0)
    if verdict:
        assert not name and not list(tmp_path.iterdir())
    else:
        assert list(frames.read(tmp_path / name)) == list(frames.records(data))


def test_voice_archive_rejects_truncation(tmp_path):
    from airsweeper.listen import frames

    mp3 = tmp_path / "short.mp3"
    mp3.write_bytes(b"audio")
    frames.attach(mp3, frames.HEADER.pack(3, 0, 160) + bytes(12))
    with pytest.raises(ValueError, match="incomplete voice records"):
        list(frames.read(mp3))


@pytest.mark.parametrize("late", [None, True])
def test_harvest_keeps_unknown_frames_unless_later_encrypted(tmp_path, monkeypatch, late):
    import wave

    from airsweeper import listen
    from airsweeper.harvest.calls import Calls
    from airsweeper.listen import frames
    from airsweeper.sigmf import Meta

    def encode(command, folder, seconds):
        (folder / command[-1]).write_bytes(b"audio")

    monkeypatch.setattr(listen, "run", encode)
    root = tmp_path / "audio"
    root.mkdir()
    wav = root / "clip.wav"
    with wave.open(str(wav), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", ""))
        stream.writeframes(bytes(640))
    frames.append_pcm(wav, frames.HEADER.pack(1, 0, 320) + bytes(18))
    meta = Meta("test", "cf32_le", 8000, 1, 320, "2025-01-01T00:00:00+00:00", "demo")
    reader = Calls(meta, tmp_path)
    row = {"sample_offset": 0, "frequency_hz": 1, "mode": "dmr", "seconds": 0.04, "file": wav.name}
    row.update(encrypted=None, privacy="unknown")
    [(_, call)] = reader.feed([("calls", row)], 0, 200)
    reader.feed([("calls", {**row, "encrypted": late})], 200, 320)
    reader.finish()
    if late:
        assert call["encrypted"] and not call["file"] and not list(root.glob("*.mp3"))
        return
    assert call["encrypted"] is None and call["privacy"] == "unknown"
    saved = list(frames.read(root / call["file"]))
    assert [(f.sample, f.skip, f.length) for f in saved] == [
        (0, 0, 160),
        (160, 0, 40),
        (200, 40, 120),
    ]


def test_journal_order_resolves_equal_wav_times(tmp_path):
    import os

    from airsweeper.listen import frames

    folder = tmp_path / "calls"
    folder.mkdir()
    (tmp_path / ".voice").mkdir()
    files = [folder / "later.wav", folder / "earlier.wav"]
    for wav, sequence in zip(files, [9, 2], strict=True):
        wav.touch()
        os.utime(wav, (1, 1))
        journal = tmp_path / ".voice" / str(wav.stat().st_ino)
        journal.write_bytes(f"{sequence:08x}".encode() + b"\x01" + bytes(9))
    assert sorted(files, key=frames.order) == files[::-1]
