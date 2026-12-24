"""Offline analogue export from invented, frequency-shifted transmissions."""

import json
import os
import sqlite3
import sys
import wave
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest

from airsweeper import cli
from airsweeper.listen.analogue import intervals, render
from airsweeper.synth import analogue, broadcast, fourfsk
from airsweeper.synth.scene import mix, write_scene


def _calls(folder, x, mode):
    for span in intervals(x, mode):
        calls, fields = render(folder, span, x)
        for call in calls:
            with wave.open(str(call.wav)) as wav:
                assert wav.getframerate() == (48000 if mode == "broadcast-fm" else 8000)
                assert wav.getnframes() > 750
            yield fields


@pytest.mark.parametrize(
    "mode",
    [
        "airband-am",
        "military-am",
        "nfm",
        "marine-fm",
        "amateur-fm",
        "business-fm",
        "repeater-fm",
        "usb",
        "lsb",
        "broadcast-fm",
    ],
)
def test_analogue_call_and_squelch(tmp_path, mode):
    rng = np.random.default_rng(2)
    rate = 48000
    if mode == "broadcast-fm":
        x = broadcast.stereo_fm(rng, 2)[::2]
        rate = 240000
    elif mode.endswith("-am"):
        x = analogue.am(rng, 2)
    elif mode in ("usb", "lsb"):
        x = analogue.ssb(rng, 2)
        if (np.angle(np.vdot(x[:-1], x[1:])) < 0) != (mode == "lsb"):
            x = x.conj()
    else:
        x = analogue.nfm(rng, 2, "dcs")
    noise = mix([], 0, rate, 2, rng, noise_rms=0.1)
    shift = np.exp(2j * np.pi * 110 * np.arange(x.size) / rate).astype(np.complex64)
    [row] = _calls(tmp_path, x * shift + noise, mode)
    assert row["snr_db"] > 4
    if mode.endswith("-fm") and rate == 48000:
        assert row["dcs_code"] == "023"
    assert not list(_calls(tmp_path, noise, mode))
    assert not list(_calls(tmp_path, noise + shift, mode))


def test_no_digital_or_adjacent_fm(tmp_path):
    rng = np.random.default_rng(3)
    x = analogue.nfm(rng, 2)
    adjacent = x * np.exp(2j * np.pi * 17000 * np.arange(x.size) / 48000)
    noise = mix([], 0, 48000, 2, rng, noise_rms=0.1)
    for other in (adjacent, fourfsk.make_dmr_base(rng, 2)):
        assert not list(_calls(tmp_path, noise + other, "nfm"))


def _encoder(tmp_path, monkeypatch):
    tool = tmp_path / "ffmpeg"
    tool.write_text(
        f"#!{sys.executable}\nimport sys,pathlib\npathlib.Path(sys.argv[-1]).write_bytes(b'encoded')"
    )
    tool.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])


def test_analogue_cli(tmp_path, monkeypatch):
    rng = np.random.default_rng(4)
    x = analogue.nfm(rng, 2, "ctcss")
    noise = mix([], 0, 48000, 2.85, rng, noise_rms=0.05)
    noise[: x.size] += x
    noise[-12000:] += analogue.nfm(np.random.default_rng(1), 0.25, "none")
    write_scene(tmp_path / "recordings", "test", noise, 440000000, 48000)
    _encoder(tmp_path, monkeypatch)
    out = tmp_path / "saved"
    db = out / "listen.db"
    args = [
        "listen",
        "440",
        "--data",
        str(tmp_path),
        "--mode",
        "short-fm",
        "--database",
        str(db),
        "--out",
        str(out),
    ]
    assert cli.main(args) == 0
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "select seconds,mp3,fields from calls where status='audio' order by utc"
        ).fetchall()
    assert len(rows) == 2
    assert {Path(row[1]) for row in rows} == set(out.glob("*.mp3"))
    first, last = [json.loads(row[2]) for row in rows]
    assert first["ctcss_hz"] == 67
    assert first["sample_offset"] == 0
    assert first["snr_db"] > 5 and first["level_db"] == first["dbfs"]
    assert 2.48 < last["sample_offset"] / 48000 < 2.56
    assert 0.29 < rows[-1][0] < 0.37
    assert not list(out.rglob("*.wav"))


def test_broadcast_ignores_narrow_duplicate(tmp_path, monkeypatch):
    rng = np.random.default_rng(2)
    write_scene(tmp_path / "recordings", "narrow", analogue.nfm(rng, 2), 440000000, 48000)
    write_scene(tmp_path / "recordings", "wide", broadcast.stereo_fm(rng, 2), 440000000, 480000)
    _encoder(tmp_path, monkeypatch)
    out = tmp_path / "saved"
    assert (
        cli.main(
            ["listen", "440", "--data", str(tmp_path), "--mode", "broadcast-fm", "--out", str(out)]
        )
        == 0
    )
    assert len(list(out.glob("*.mp3"))) == 1
    row = json.loads((out / "calls.jsonl").read_text())
    assert row["seconds"] == pytest.approx(2, abs=0.01)
    assert row["width_hz"] == 200000


def test_broadcast_cannot_wrap_at_band_edge(tmp_path, monkeypatch, capsys):
    rng = np.random.default_rng(2)
    write_scene(tmp_path / "recordings", "edge", broadcast.stereo_fm(rng, 1), 440000000, 480000)
    _encoder(tmp_path, monkeypatch)
    out = tmp_path / "saved"
    assert (
        cli.main(
            [
                "listen",
                "440.15",
                "--data",
                str(tmp_path),
                "--mode",
                "broadcast-fm",
                "--out",
                str(out),
            ]
        )
        != 0
    )
    assert "usable recording bandwidth" in capsys.readouterr().err
    assert not list(out.glob("*.mp3"))


@pytest.mark.parametrize("mode", ["broadcast-fm", "nfm", "airband-am", "usb"])
def test_continuous_call_across_blocks(tmp_path, monkeypatch, mode):
    from airsweeper.listen import analogue as reader

    rng = np.random.default_rng(2)
    if mode == "broadcast-fm":
        x = broadcast.stereo_fm(rng, 3)[::2]
    elif mode == "nfm":
        x = analogue.nfm(rng, 3, "dcs")
    elif mode == "usb":
        x = analogue.ssb(rng, 3)
        if np.angle(np.vdot(x[:-1], x[1:])) < 0:
            x = x.conj()
    else:
        x = analogue.am(rng, 3)
    x = x[:-17]
    outputs = []
    for blocks in (200, 17):
        monkeypatch.setattr(reader, "BLOCK_FRAMES", blocks)
        [span] = intervals(x, mode)
        [call], fields = render(tmp_path, span, x)
        assert call.wav is not None
        outputs.append((span, fields, call.wav.read_bytes()))
    assert outputs[0] == outputs[1]


def test_long_broadcast_workspace(tmp_path):
    import tracemalloc

    # Allocate the input before measuring the workspace, as for a file-backed channel.
    block = broadcast.stereo_fm(np.random.default_rng(2), 1)[::2]
    peaks = []
    for repetitions in (6, 18):
        iq = np.tile(block, repetitions)
        tracemalloc.start()
        try:
            [span] = intervals(iq, "broadcast-fm")
            [call], _ = render(tmp_path, span, iq)
            assert call.seconds == pytest.approx(repetitions, abs=0.02)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
    assert peaks[1] < peaks[0] * 1.25


@pytest.mark.parametrize("inverted", [False, True])
def test_dcs_call_preserves_polarity_choices(tmp_path, inverted):
    rng = np.random.default_rng(2)
    x = analogue.nfm(rng, 2, "dcs")
    [fields] = _calls(tmp_path, x.conj() if inverted else x, "nfm")
    choices = [(fields["dcs_code"], fields["inverted"])]
    choices.extend((item["code"], item["inverted"]) for item in fields["alternatives"])
    assert ("023", inverted) in choices
    assert ("047", not inverted) in choices


def test_listen_regroups_after_each_run(tmp_path, monkeypatch):
    _encoder(tmp_path, monkeypatch)
    out = tmp_path / "saved"
    db = out / "listen.db"
    for i in range(2):
        write_scene(
            tmp_path / "recordings",
            f"sample{i}",
            analogue.nfm(np.random.default_rng(4), 2, "ctcss"),
            440000000,
            48000,
            start=f"2025-01-01T00:00:0{4 * i}Z",
        )
        assert (
            cli.main(
                [
                    "listen",
                    "440",
                    "--data",
                    str(tmp_path),
                    "--mode",
                    "short-fm",
                    "--database",
                    str(db),
                    "--out",
                    str(out),
                ]
            )
            == 0
        )
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("select count(*) from calls").fetchone() == (i + 1,)
            rows = conn.execute("""SELECT m.ordinal,g.id,c.event_key
                FROM conversation_members m JOIN conversations g ON g.id=m.conversation
                JOIN calls c ON c.id=m.call ORDER BY m.ordinal""").fetchall()
            assert [r[0] for r in rows] == list(range(i + 1))
            assert all(r[1] == rows[0][2] for r in rows)
