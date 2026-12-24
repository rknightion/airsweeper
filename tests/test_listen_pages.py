"""Invented paging transmissions, word checks, external process and local writer."""

import json
import sqlite3
import subprocess
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli, listen_paging
from airsweeper.synth import paging
from airsweeper.synth.scene import mix, write_scene


@pytest.mark.parametrize("mode", ["pocsag", "flex"])
def test_paging_export(tmp_path, monkeypatch, mode, capsys):
    def external(command, **kwargs):
        assert command[0] == "multimon-ng" and kwargs["check"]
        assert kwargs["capture_output"] and len(kwargs["input"]) > 22050
        page = b"POCSAG1200: Address:  1 Function: 3 Alpha: example"
        if mode == "flex":
            page = b"FLEX_NEXT|time|1600/4|00.000.A|0001|S|ALN|flags|example"
        return subprocess.CompletedProcess(
            command,
            0,
            b"\n".join([page, page, b"FLEX_NEXT|1600/4|00.000.A|BCH|POS|0:88|1:0|2:0|U:0"]),
        )

    monkeypatch.setattr(listen_paging.subprocess, "run", external)
    rng = np.random.default_rng(1)
    make = paging.make_pocsag if mode == "pocsag" else paging.make_flex
    iq = make(rng, 6)
    iq *= np.exp(2j * np.pi * 120 * np.arange(iq.size) / 48000)
    iq += mix([], 0, 48000, 6, rng, noise_rms=0.06)
    write_scene(tmp_path / "recordings", "sample", iq, 440000000, 48000)
    out = tmp_path / "saved"
    db = out / "listen.db"
    args = [
        "listen",
        "440",
        "--data",
        str(tmp_path),
        "--mode",
        mode,
        "--database",
        str(db),
        "--out",
        str(out),
    ]
    assert cli.main(args) != 0
    assert not db.exists()
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("select fields from messages where passed=1").fetchall()
    assert len(rows) == 2
    item = json.loads(rows[0][0])
    assert item["decoded"]["text"] == "example"
    assert item["decoded"]["address"] == ("0001" if mode == "flex" else 1)
    assert item["sample_offset"] == 0
    assert item["decoder"] == "multimon-ng" and item["decoder_version"] == 1
    assert item["decoded"]["time_basis"] == "range"
    assert 5.9 < item["decoded"]["time_window_s"] <= 6
    assert "example" not in str(capsys.readouterr())


def test_pager_noise_and_failure(monkeypatch):
    x = mix([], 0, 48000, 2, np.random.default_rng(9))

    def empty(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 0, b"POCSAG1200: Address:  1 Function: 2 Alpha: example"
        )

    monkeypatch.setattr(listen_paging.subprocess, "run", empty)
    assert listen_paging.read(x, 48000, "pocsag") == ([], (0, 0))

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "multimon-ng", stderr=b"private")

    monkeypatch.setattr(listen_paging.subprocess, "run", fail)
    with pytest.raises(ValueError, match=r"^multimon-ng failed to read the channel$"):
        listen_paging.read(x, 48000, "flex")


@pytest.mark.parametrize("speed", [512, 1200, 2400, 0], ids=["512", "1200", "2400", "flex"])
def test_pages_across_processing_boundaries(speed):
    import shutil

    if not shutil.which("multimon-ng"):
        pytest.skip("requires multimon-ng with FLEX_NEXT")
    iq = paging.crossing_pages(speed)
    rows, _ = listen_paging.read(iq, paging.RATE, "pocsag" if speed else "flex")
    texts = [row["text"].split("<NUL>")[0] for _, _, row in rows if row["text"]]
    assert texts == [paging.TEXT, paging.TEXT]
    assert [at for at, _, item in rows if item["text"]] == pytest.approx([30, 60], abs=0.4)
    assert all(row["time_basis"] == ("address" if speed else "frame") for _, _, row in rows)


def test_decoder_keeps_one_stream_per_clock(monkeypatch):
    lengths = []

    def external(command, **kwargs):
        stream = kwargs["stdin"]
        lengths.append(len(stream.read()) // 2)
        return subprocess.CompletedProcess(command, 0, b"")

    monkeypatch.setattr(listen_paging.subprocess, "run", external)
    iq = paging.crossing_pages(512)
    listen_paging.read(iq, paging.RATE, "pocsag")
    assert 1 <= len(lengths) <= 2
    assert all(abs(n / listen_paging.AUDIO_RATE - 64) < 0.1 for n in lengths)


@pytest.mark.parametrize("speed", [512, 0])
def test_overlapping_timed_page_exports(speed, tmp_path):
    import shutil
    from datetime import UTC, datetime, timedelta

    from airsweeper import listen_store
    from airsweeper.listen import decode_channel
    from airsweeper.listen.recordings import Cut

    if not shutil.which("multimon-ng"):
        pytest.skip("requires multimon-ng with FLEX_NEXT")
    iq = paging.crossing_pages(speed)
    rate = paging.RATE
    hz = 440000000
    mode = "pocsag" if speed else "flex"
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with listen_store.run(tmp_path / "listen.db", {}) as (db, run):
        for a, b in ((0, 63), (0, 45), (40, 63)):
            cut = Cut(
                tmp_path / "generated",
                start + timedelta(seconds=a),
                rate,
                hz,
                rate,
                "ci8",
                128,
                a * rate,
                b * rate,
                (),
            )
            rows = decode_channel(cut, hz, iq[a * rate : b * rate], mode, work=tmp_path).messages
            assert len(rows) == (2 if b - a == 63 else 1)
            listen_store.write(db, run, tmp_path, [("messages", r) for r in rows], cut.recording())
            stamps = [
                (datetime.fromisoformat(r[0]) - start).total_seconds()
                for r in db.execute("select utc from messages order by utc")
            ]
            assert stamps == pytest.approx([30, 60], abs=0.4)


@pytest.mark.parametrize("speed", [512, 1200, 2400, 0])
def test_page_locations_without_external_reader(speed, monkeypatch):
    # Capture the generated address from the synthesiser independently of the demodulator.
    frame, words = paging._pocsag_message(np.random.default_rng(11), 1)
    address = (int.from_bytes(np.packbits(words[0]).tobytes()) >> 13) * 8 + frame
    line = f"POCSAG{speed}: Address: {address} Function: 3 Alpha: example".encode()
    if not speed:
        line = b"FLEX_NEXT|time|1600/2|01.002.A|0001|S|ALN|flags|example\nFLEX_NEXT|1600/2|01.002.A|BCH|POS|0:88|1:0|2:0|U:0"

    def external(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 0, b"\n".join([line, line.replace(b"01.002.", b"01.018.")])
        )

    monkeypatch.setattr(listen_paging.subprocess, "run", external)
    rows, _ = listen_paging.read(
        paging.crossing_pages(speed), paging.RATE, "pocsag" if speed else "flex"
    )
    assert [at for at, _, _ in rows] == pytest.approx([30, 60], abs=0.4)


def test_flex_ambiguous_route_keeps_range():
    pages = [{"routing": "01.002.A"}, {"routing": "01.002.B"}]
    listen_paging._place(pages, {(1, 2): [15.0, 255.0]}, None)
    assert all("at" not in row for row in pages)


@pytest.mark.parametrize("length", [12, 42])
def test_clock_changes_only_inside_the_burst(length, monkeypatch):
    # A two second active span ending four seconds into the final block.
    rate = paging.RATE
    base = length - 12
    iq = np.zeros(length * rate, np.complex64)
    iq[(base + 2) * rate : (base + 4) * rate] = 1
    monkeypatch.setattr(listen_paging, "windows", lambda chunk, fs, *args: [(2 * fs, 4 * fs)])
    monkeypatch.setattr(listen_paging, "clock", lambda *args: (1.01, 1.0))
    observed = []

    def read(pcm, mode, stream=None, clock_map=None):
        if clock_map:
            observed.extend(np.interp(np.array([1.0, 3.01, 4.02, 10.02]) + base, *clock_map))

    monkeypatch.setattr(listen_paging, "_read", read)
    list(listen_paging._variants(iq, rate, "pocsag"))
    assert observed == pytest.approx(np.array([1, 3, 4, 10]) + base, abs=0.00015)
