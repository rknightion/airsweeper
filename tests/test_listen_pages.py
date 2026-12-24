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
    item = json.loads(rows[0][0])
    assert item["decoder"] == "listen_paging" and item["decoder_version"] == 2
    if mode == "flex":
        assert len(rows) == 2
        assert item["decoded"]["text"] == "example"
        assert item["decoded"]["address"] == "0001"
        assert item["sample_offset"] == 0
        assert item["decoded"]["time_basis"] == "range"
        assert 5.9 < item["decoded"]["time_window_s"] <= 6
    else:
        # Only actual codewords, never the invented external line.
        assert item["decoded"]["text"].startswith(paging.TEXT)
        assert item["decoded"]["time_basis"] == "address"
        assert item["sample_offset"] > 0
        assert all("example" not in fields for (fields,) in rows)
    output = str(capsys.readouterr())
    assert "example" not in output and paging.TEXT not in output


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

    if not speed and not shutil.which("multimon-ng"):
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
    iq = paging.make_flex(np.random.default_rng(7), 63)
    listen_paging.read(iq, paging.RATE, "flex")
    assert 1 <= len(lengths) <= 2
    assert all(abs(n / listen_paging.AUDIO_RATE - 64) < 0.1 for n in lengths)


@pytest.mark.parametrize("speed", [512, 0])
def test_overlapping_timed_page_exports(speed, tmp_path):
    import shutil
    from datetime import UTC, datetime, timedelta

    from airsweeper import listen_store
    from airsweeper.listen import decode_channel
    from airsweeper.listen.recordings import Cut

    if not speed and not shutil.which("multimon-ng"):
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


@pytest.mark.parametrize("errors", [0, 1, 2, 3])
def test_adjacent_addresses_and_checked_body(errors, monkeypatch):
    # This is deliberately plausible output for an address which *is* in
    # the signal. A count of other valid words cannot prove this text.
    _, words = paging._pocsag_message(np.random.default_rng(11), 1)
    address = (int.from_bytes(np.packbits(words[0]).tobytes()) >> 13) * 8

    def wrong(command, **kwargs):
        line = f"POCSAG1200: Address: {address} Function: 3 Alpha: FALSE"
        return subprocess.CompletedProcess(command, 0, line.encode())

    monkeypatch.setattr(listen_paging.subprocess, "run", wrong)
    iq = paging.adjacent_pages(address_errors=1, text_errors=errors)
    for before, after in [(0, 0), (len(iq) // 3, 0), (0, 7 * paging.RATE), (0, 9 * paging.RATE)]:
        rows, _ = listen_paging.read(np.pad(iq, (before, after)), paging.RATE, "pocsag")
        assert [v["text"] for _, check, v in rows if check and v["address"] == address] == ["", ""]
        assert len(rows) == 3
        _, check, fields = rows[2]
        assert fields["address_corrected"]
        if errors == 3:
            assert not check and fields["certainty"] == "uncertain" and fields["text"] is None
        else:
            assert check and fields["text"].startswith(paging.TEXT)
            assert fields["corrected_words"] == 1 + bool(errors)
            assert fields["corrected_bits"] == errors + 1


def test_flex_only_its_own_checked_phase(monkeypatch):
    def external(command, **kwargs):
        lines = [
            b"FLEX_NEXT|time|1600/4|00.000.A|0001|S|ALN|flags|damaged",
            b"FLEX_NEXT|1600/4|00.000.A|BCH|POS|0:87|1:0|2:0|U:1",
            b"FLEX_NEXT|time|1600/4|00.000.B|0002|S|ALN|flags|good",
            b"FLEX_NEXT|1600/4|00.000.B|BCH|POS|0:86|1:1|2:1|U:0",
            b"FLEX_NEXT|time|1600/4|00.001.B|0003|S|ALN|flags|unproved",
        ]
        return subprocess.CompletedProcess(command, 0, b"\n".join(lines))

    monkeypatch.setattr(listen_paging.subprocess, "run", external)
    rows, counts = listen_paging.read(
        paging.make_flex(np.random.default_rng(1), 4), paging.RATE, "flex"
    )
    assert counts == (175, 1)
    [(_, check, data)] = rows
    assert check and data["text"] == "good"
    assert data["phase_corrected_words"] == 2 and data["phase_corrected_bits"] == 3


def test_unchecked_page_not_recorded_as_a_checked_message(tmp_path):
    iq = np.pad(paging.adjacent_pages(text_errors=3), 10000)
    write_scene(tmp_path / "recordings", "damaged", iq, 440000000, paging.RATE)
    db = tmp_path / "saved" / "listen.db"
    assert (
        cli.main(
            [
                "listen",
                "440",
                "--data",
                str(tmp_path),
                "--mode",
                "pocsag",
                "--database",
                str(db),
                "--out",
                str(db.parent),
                "--save-data",
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "select passed,text,fields from messages order by sample_offset"
        ).fetchall()
    assert [r[0] for r in rows] == [1, 1, 0]
    assert not rows[2][1] and json.loads(rows[2][2])["decoded"]["certainty"] == "uncertain"


@pytest.mark.parametrize("speed", [512, 1200, 2400, 0])
def test_page_window_union(speed):
    import shutil

    if not speed and not shutil.which("multimon-ng"):
        pytest.skip("requires multimon-ng with FLEX_NEXT")
    rate = paging.RATE
    iq = paging.crossing_pages(speed)[27 * rate : 33 * rate]
    mode = "pocsag" if speed else "flex"

    def identities(y):
        from airsweeper.listen_store import page_identity

        return [page_identity(d) for _, check, d in listen_paging.read(y, rate, mode)[0] if check]

    reference = identities(iq)
    assert len(reference) == 1
    assert (
        identities(np.pad(iq, (2 * rate, 0))) == identities(np.pad(iq, (0, 2 * rate))) == reference
    )
    rng = np.random.default_rng(9)
    noise = 0.01 * (rng.normal(size=len(iq)) + 1j * rng.normal(size=len(iq)))
    assert not identities(noise)
    assert not identities(noise + iq * np.exp(2j * np.pi * 0.41 * np.arange(len(iq))))


@pytest.mark.parametrize("speed", [512, 1200, 2400, 0])
@pytest.mark.parametrize("lookahead", [False, True])
def test_harvest_joins_only_contiguous_cuts(speed, lookahead):
    import shutil

    from airsweeper.channel import Channel
    from airsweeper.harvest import amateur, decode, events
    from airsweeper.harvest.stream import Tuning
    from airsweeper.model import Candidate, Span
    from airsweeper.sigmf import Meta

    if not speed and not shutil.which("multimon-ng"):
        pytest.skip("requires multimon-ng with FLEX_NEXT")
    rate = paging.RATE
    iq = paging.crossing_pages(speed)[27 * rate : 33 * rate]
    decoder = "packet-pocsag" if speed else "packet-flex"
    meta = Meta("scene", "cf32_le", rate, 440000000, 8 * rate, "2000-01-01T00:00:00Z", "scene")

    def run(gap):
        ctx = decode.reader_context(decoder)
        assert ctx.before == ctx.ahead == 4 and ctx.owns_overlap
        assert ctx.packet_history is events.PageJoin
        history = ctx.packet_history()
        tune = Tuning(440000000, 18000)
        frames = []
        times = []
        for start, x in [
            (0, iq[: 3 * rate]),
            (3 + gap, iq[3 * rate :]),
            (6 + gap, np.zeros(rate, "c8")),
        ]:
            spans = (Span(start, start + len(x) / rate),)
            candidate = Candidate(0, 439991000, 440009000, 440000000, 20, 24, 1, spans)
            cut = Channel(candidate, rate, x, spans, 1e-6)
            frames.append((start, tune, cut, start * rate + len(x)))
        for (_, _, cut, _), extra in amateur.extended(frames, {tune: ctx.ahead}):
            rows, _ = events.packets(
                meta, cut, decoder, True, history=history, extra=extra if lookahead else None
            )
            if lookahead:
                assert all(
                    cut.times[0].start <= row["sample_offset"] / rate < cut.times[0].stop
                    for _, row in rows
                    if row["passed"]
                )
            times.extend(row["sample_offset"] / rate for _, row in rows if row["passed"])
        return times

    assert run(0) == pytest.approx([3], abs=0.4)
    assert not run(1)


def test_competing_clocks_cannot_vote_by_page_count():
    earlier = {"address": 1, "function": 3, "at": 0.1, "text": "example", "corrected_bits": 0}
    other = dict(earlier, at=0.104, text="competing")
    repeat = dict(earlier, at=0.114)
    later = dict(earlier, at=0.2)
    merged = list(listen_paging._combine([[earlier, repeat], [other, later]], "pocsag"))
    assert len(merged) == 3
    assert merged[0]["certainty"] == "uncertain" and merged[0]["text"] is None
    assert merged[1:] == [repeat, later]
    assert not list(listen_paging._combine([[earlier], [dict(other, address=2)]], "pocsag"))


@pytest.mark.parametrize("mode", ["pocsag", "flex"])
@pytest.mark.parametrize("seconds", [20, 60, 180])
def test_continuous_pages(mode, seconds):
    import shutil

    from airsweeper.channel import Channel
    from airsweeper.harvest.events import PageJoin
    from airsweeper.listen_bursts import spans
    from airsweeper.model import Candidate, Span

    rate = paging.RATE
    iq, expected = paging.continuous_pages(mode, seconds)
    cuts = list(spans(iq, rate, paging=True))
    assert len(cuts) == 1
    start, end = cuts[0]
    assert start <= rate and end >= (seconds + 1) * rate
    if mode == "flex" and not shutil.which("multimon-ng"):
        pytest.skip("full FLEX read requires multimon-ng with FLEX_NEXT")

    def times(rows):
        return [at for at, check, row in rows if check and row["text"].startswith(paging.TEXT)]

    assert times(listen_paging.read(iq, rate, mode)[0]) == pytest.approx(expected, abs=0.005)

    # The same pages must survive the harvest's window boundaries exactly once.
    history = PageJoin()
    recovered = []
    for first in range(0, seconds + 2, 10):
        part = iq[first * rate : (first + 10) * rate]
        intervals = (Span(first, first + len(part) / rate),)
        candidate = Candidate(0, -9000, 9000, 0, 20, 24, 1, intervals)
        cut = Channel(candidate, rate, part, intervals, 1e-6)
        rows, _ = listen_paging.read(part, rate, mode)
        recovered.extend(first + at for at in times(history.join(cut, mode, rows)))
    assert recovered == pytest.approx(expected, abs=0.005)


@pytest.mark.parametrize("paging_gate,seconds", [(False, 4), (True, 22)])
def test_only_real_gap_splits_two_carriers(paging_gate, seconds):
    from airsweeper.listen_bursts import spans

    rate = 48000
    iq = np.ones((seconds * 2 + 1) * rate, np.complex64)
    iq[seconds * rate : (seconds + 1) * rate] *= 0.02
    first, last = spans(iq, rate, paging=paging_gate)
    assert first[0] == 0 and last[1] == len(iq)
    assert seconds <= first[1] / rate < seconds + 0.05
    assert seconds + 0.95 < last[0] / rate <= seconds + 1


def test_flex_restart_keeps_whole_and_burst_phases(monkeypatch):
    rate = paging.RATE
    iq = np.full(10 * rate, 0.02, np.complex64)
    iq[rate : 3 * rate] = 1

    def external(command, **kwargs):
        # A restart loses phase B. Only the local gain recovers C.
        full = len(kwargs["input"]) > 8 * listen_paging.AUDIO_RATE * 2
        phases = "AB" if full else "AC"
        lines = []
        for phase in phases:
            lines.append(f"FLEX_NEXT|time|3200/4|01.001.{phase}|0001|S|ALN|flags|example")
            lines.append(f"FLEX_NEXT|3200/4|01.001.{phase}|BCH|POS|0:88|1:0|2:0|U:0")
        return subprocess.CompletedProcess(command, 0, "\n".join(lines).encode())

    monkeypatch.setattr(listen_paging.subprocess, "run", external)
    rows, _ = listen_paging.read(iq, rate, "flex")
    assert sorted(item["routing"] for _, check, item in rows if check) == [
        "01.001.A",
        "01.001.B",
        "01.001.C",
    ]
