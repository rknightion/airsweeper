"""Exercise the offline opt-in through the CLI, using only generated recordings."""

from __future__ import annotations

import csv
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from compression import zstd
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from airsweeper import cli, sigmf
from airsweeper.listen.bank import RATE, channels, stretches
from airsweeper.listen.positions import checked
from airsweeper.listen.recordings import find, utc
from airsweeper.listen.sync import recognise, transmissions
from airsweeper.storage import Folder
from airsweeper.synth import fourfsk as f
from airsweeper.synth import generators
from airsweeper.synth import listen as made
from airsweeper.synth.scene import Placement, mix, write_scene

HZ = 440_000_000
MODES = {
    "dmr": f.make_dmr_base,
    "p25-1": f.make_p25_1,
    "p25-2": f.make_p25_2,
    "m17": f.make_m17,
    "dpmr": f.make_dpmr,
    "ysf": f.make_ysf,
    "dstar": f.make_dstar,
    "nxdn48": f.make_nxdn,
    "nxdn96": f.make_nxdn_wide,
    "x2-tdma": made.x2,
}


@pytest.mark.parametrize("mode", MODES)
def test_sync_before_external_reader(mode):
    rng = np.random.default_rng(3)
    iq = MODES[mode](rng, 2)
    noise = mix([], HZ, RATE, 2, rng, noise_rms=0.27)
    shifted = iq * np.exp(2j * np.pi * 160 * np.arange(iq.size) / RATE)
    assert [(g.mode, g.encrypted) for g in recognise((shifted + noise).astype(np.complex64))] == [
        (mode, False if mode in ("dmr", "p25-1", "m17") else None)
    ]
    assert not recognise(noise, mode)
    assert not recognise(iq[:100])


@pytest.mark.parametrize("datatype", ["ci8", "ci16_le", "cf32_le"])
def test_linked_zstd_and_plain_share_one_clock(tmp_path, datatype):
    rng = np.random.default_rng(11)
    store = Folder(tmp_path / "data")
    folder = tmp_path / "extra"
    gen = generators()
    wanted = [HZ - 20000, HZ + 20000]
    iq = mix(
        [Placement(gen["m17"], wanted[0], 20), Placement(gen["ysf"], wanted[1], 24)],
        HZ,
        100000,
        3,
        rng,
        noise_rms=0.04,
    )
    meta = write_scene(folder, "a", iq, HZ, 100000, format_=datatype)
    path = folder / meta.file
    path.with_name(path.name + ".zst").symlink_to(tmp_path / "compressed")
    (tmp_path / "compressed").write_bytes(zstd.compress(path.read_bytes()))
    header = folder / "a.sigmf-meta"
    doc = json.loads(header.read_text())
    doc["global"] = {k: v for k, v in doc["global"].items() if k.startswith("core:")}
    header.write_text(json.dumps(doc))
    folder.joinpath("cycle").symlink_to(folder)

    def read():
        [(cut, freqs)] = find(
            store, [folder], wanted, utc("2026-01-01T00:00:00.5Z"), utc("2026-01-01T00:00:02.5Z")
        )
        assert cut.first == 50000
        assert freqs == wanted
        return np.concatenate(list(channels(cut, wanted, 2)), axis=1)

    plain = read()
    assert plain.shape == (2, 2 * RATE)
    assert [[g.mode for g in recognise(x)] for x in plain] == [["m17"], ["ysf"]]
    path.unlink()
    np.testing.assert_array_equal(read(), plain)


def test_prefer_narrow_and_date_gaps(tmp_path):
    folder = Folder(tmp_path)
    iq = f.make_dmr_base(np.random.default_rng(1), 2)
    write_scene(folder.recordings, "wide", np.repeat(iq, 2), HZ, RATE * 2)
    meta = write_scene(folder.recordings, "cut", iq, HZ, RATE)
    [(cut, wanted)] = find(folder, [], [HZ], None, None)
    assert cut.rate == RATE and wanted == [HZ]
    sigmf.write_meta(folder.recordings, replace(meta, gaps=((RATE, RATE),)))
    result = list(find(folder, [folder.recordings / "cut.sigmf-data"], [HZ], None, None))
    assert result[1][0].start == utc("2026-01-01T00:00:02Z")


@pytest.mark.parametrize(
    "damage", ["missing", "bad_json", "bad_header", "short", "truncated_zstd", "early_zstd"]
)
@pytest.mark.parametrize("database", [False, True])
def test_bad_input_keeps_later_calls_and_retries(programs, capsys, damage, database):
    folder = Folder(programs)
    iq = f.make_dmr_base(np.random.default_rng(1), 2)
    meta = write_scene(folder.recordings, "a", iq, HZ, RATE)
    write_scene(folder.recordings, "b", iq, HZ, RATE)
    data = folder.recordings / meta.file
    header = folder.recordings / "a.sigmf-meta"
    original = data.read_bytes()
    text = header.read_bytes()
    if damage == "missing":
        data.unlink()
    elif damage == "bad_json":
        header.write_text("not valid metadata")
    elif damage == "bad_header":
        doc = json.loads(text)
        del doc["captures"][0]["core:frequency"]
        header.write_text(json.dumps(doc))
    elif damage == "short":
        data.write_bytes(original[:1000])
    elif damage == "early_zstd":
        data.write_bytes(zstd.compress(original[:1000]))
    else:
        data.write_bytes(zstd.compress(original)[:200])
    out = programs / "result"
    args = ["listen", "440", "--data", str(programs), "--out", str(out)]
    db = out / "listen.db"
    if database:
        args += ["--database", str(db)]

    def report():
        if database:
            from contextlib import closing

            with closing(sqlite3.connect(db)) as conn:
                assert not conn.execute("SELECT 1 FROM calls WHERE status='failed'").fetchone()
                return [
                    row
                    for (batch,) in conn.execute("SELECT batch FROM progress")
                    for row in json.loads(batch)["calls"]
                ]
        with (out / "calls.csv").open() as stream:
            return list(csv.DictReader(stream))

    assert cli.main(args) == 1
    err = capsys.readouterr().err
    assert "1 failed" in err
    rows = report()
    assert sorted(row["status"] for row in rows) == ["audio", "encrypted-skip", "failed"]
    assert len(list(out.glob("*.mp3"))) == 1
    assert not list(out.glob(".listen-*"))
    data.write_bytes(original)
    header.write_bytes(text)
    assert cli.main(args) == 0
    assert len(list(out.glob("*.mp3"))) == 2
    assert sorted(row["status"] for row in report()) == ["audio"] * 2 + ["encrypted-skip"] * 2
    if database:
        assert not list(out.glob("*.jsonl"))


@pytest.mark.parametrize("fault", ["folder", "removed"])
@pytest.mark.parametrize("database", [False, True])
def test_readable_again_clears_failure(programs, monkeypatch, fault, database):
    root = programs / "input"
    root.mkdir()
    out = programs / "result"
    args = ["listen", "440", "--data", str(programs), "--in", str(root), "--out", str(out)]
    db = out / "listen.db"
    if database:
        args += ["--database", str(db)]

    def failures():
        if database:
            from contextlib import closing

            with closing(sqlite3.connect(db)) as connection:
                return [
                    row
                    for (batch,) in connection.execute("SELECT batch FROM progress")
                    for row in json.loads(batch)["calls"]
                ]
        return [json.loads(line) for line in (out / "calls.jsonl").read_text().splitlines()]

    header = root / "other.sigmf-meta"
    if fault == "removed":
        header.write_text("{}")
    with monkeypatch.context() as denied:
        if fault == "folder":
            listing = Path.iterdir

            def unavailable(path):
                if path == root:
                    raise PermissionError
                return listing(path)

            denied.setattr(Path, "iterdir", unavailable)
        assert cli.main(args) == 1
    assert [r["status"] for r in failures()] == ["failed"]
    if fault == "removed":
        header.write_text(json.dumps({"global": {"airsweeper:removed": True}, "captures": [{}]}))
    for _ in range(2):
        assert cli.main(args) == 0
        assert not failures()
        if not database:
            assert (out / ".listen.jsonl").read_text() == ""
        else:
            assert not list(out.glob("*.jsonl"))


def test_broken_narrow_cut_leaves_wider_recording_available(programs):
    folder = Folder(programs)
    iq = f.make_dmr_base(np.random.default_rng(1), 2)
    meta = write_scene(folder.recordings, "narrow", iq, HZ, RATE)
    write_scene(folder.recordings, "wide", np.repeat(iq, 2), HZ, 2 * RATE)
    (folder.recordings / meta.file).write_bytes(b"short")
    out = programs / "out"
    assert cli.main(["listen", "440", "--data", str(programs), "--out", str(out)]) == 1
    assert len(list(out.glob("*.mp3"))) == 1
    assert "wide.sigmf-data" in (out / "calls.csv").read_text()


def test_gate_preserves_continuous_and_weak_calls():
    rng = np.random.default_rng(12)
    iq = f.make_dmr_base(rng, 12)
    assert list(stretches(iq)) == [(0, iq.size)]
    assert len(list(transmissions(iq, "auto"))) == 1
    gen = generators()["m17"]
    iq = mix([Placement(gen, HZ, 9, 0, 1.1), Placement(gen, HZ, 12, 3, 3)], HZ, RATE, 6, rng)
    calls = list(transmissions(iq, "auto"))
    assert [tx.mode for tx in calls] == ["m17", "m17"]
    assert calls[0].first == 0 and calls[0].stop >= RATE
    assert calls[1].first <= 3 * RATE and calls[1].stop == iq.size


def _tool(folder: Path, name: str, body: str) -> None:
    exe = folder / name
    exe.write_text(f"#!{sys.executable}\n" + body)
    exe.chmod(0o700)


@pytest.fixture
def programs(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    _tool(
        tmp_path,
        "dsd-fme",
        """import sys,wave
from pathlib import Path
assert sys.argv[1] == "-fs"
assert "-P" in sys.argv and "-J" in sys.argv
with wave.open("input.wav","rb") as wav:
    assert wav.getframerate()==48000 and wav.getnchannels()==1
    samples=wav.readframes(8000)
Path("calls").mkdir()
with open("events","w") as events:
    for slot, tgt, src in ((1,7654321,1234567),(2,2,2)):
        print(f"SLOT {slot} TGT={tgt} SRC={src} Group Call")
        print(f"DMR TGT: 00{tgt}; SRC: 00{src}; CC: 05;"+(" ENC;" if slot==2 else ""),file=events)
        with wave.open(f"calls/20010101_000000_TGT_{tgt}_SRC_{src}.wav","wb") as w:
            w.setparams((1,2,8000,0,"NONE",""))
            w.writeframes(samples)
""",
    )
    _tool(
        tmp_path,
        "ffmpeg",
        """import sys
from pathlib import Path
source = Path(sys.argv[sys.argv.index("-i")+1]).name
if source == "test_TGT_2_SRC_1.wav":
    assert "_dmr_" not in sys.argv[-1] and "_tg2_src1_" in sys.argv[-1]
elif "_ysf_" in sys.argv[-1]:
    assert source in ("0_TGT_2_SRC_1.wav", "1_TGT_2_SRC_1.wav")
else:
    assert source.endswith("_SRC_1234567.wav")
Path(sys.argv[-1]).write_bytes(b"encoded")
""",
    )
    return tmp_path


def test_cli_both_slots_two_frequencies_and_cleanup(programs):
    folder = Folder(programs)
    gen = replace(generators()["dmr"], make=f.make_dmr_base)
    iq = mix(
        [Placement(gen, HZ, 22), Placement(gen, HZ + 30000, 20)],
        HZ,
        120000,
        3,
        np.random.default_rng(2),
    )
    write_scene(folder.recordings, "wide", iq, HZ, 120000)
    out = programs / "result"
    assert (
        cli.main(
            [
                "listen",
                "440",
                "440.03",
                "--data",
                str(programs),
                "--out",
                str(out),
                "--format",
                "aac",
                "--from",
                "2026-01-01T00:00:01Z",
            ]
        )
        == 0
    )
    calls = [json.loads(line) for line in (out / "calls.jsonl").read_text().splitlines()]
    assert len(calls) == 4
    with (out / "calls.csv").open() as stream:
        assert len(list(csv.DictReader(stream))) == 4
    assert {c["frequency_hz"] for c in calls} == {HZ, HZ + 30000}
    for c in calls:
        assert c["encrypted"] == (c["slot"] == 2)
        assert c["code"] == "CC 05"
        assert c["utc"].startswith("2026-01-01T00:00:01")
        assert c["seconds"] == 1 and c["dbfs"] < 0
        if c["encrypted"]:
            assert not c["file"]
        else:
            assert "_dmr_s1_tg7654321_src1234567_" in c["file"]
            assert (out / c["file"]).is_file()
    assert len(list(out.glob("*.aac"))) == 2
    assert {p.suffix for p in out.iterdir()} == {".csv", ".jsonl", ".geojson", ".aac"}


def test_failure_is_counted_and_no_diagnostic_is_published(programs, capsys):
    _tool(programs, "dsd-fme", 'print("private diagnostic")\nraise SystemExit(3)')
    write_scene(
        programs / "recordings", "a", f.make_dmr_base(np.random.default_rng(2), 2), HZ, RATE
    )
    out = programs / "result"
    assert cli.main(["listen", "440", "--data", str(programs), "--out", str(out)]) == 1
    err = capsys.readouterr().err
    assert "1 failed" in err and "private diagnostic" not in err
    with (out / "calls.csv").open() as stream:
        [row] = csv.DictReader(stream)
    assert row["status"] == "failed" and not row["file"] and row["mode"] == "dmr"
    assert float(row["seconds"]) > 1
    assert all(
        p.suffix in {".jsonl", ".csv", ".geojson"} and b"private diagnostic" not in p.read_bytes()
        for p in out.iterdir()
    )


def test_progress_survives_failure_and_skips_finished_channels(programs, monkeypatch, capsys):
    import airsweeper.listen as export

    out = programs / "result"
    gen = replace(generators()["dmr"], make=f.make_dmr_base)
    iq = mix(
        [Placement(gen, HZ, 22), Placement(gen, HZ + 30000, 20)],
        HZ,
        120000,
        3,
        np.random.default_rng(2),
    )
    for stem in ("a", "b", "c"):
        write_scene(programs / "recordings", stem, iq, HZ, 120000)
    real = export.extract
    log = []

    def extract(cut, wanted, *args):
        if cut.data.name.startswith("b.") and len(log) == 1:
            assert len(list(out.glob("*.mp3"))) == 1
            assert len((out / "calls.jsonl").read_text().splitlines()) == 2
            _tool(programs, "dsd-fme", "raise SystemExit(3)")
        elif cut.data.name.startswith("c."):
            (programs / "dsd-fme").write_text(tool)
        log.append((cut.data.name, list(wanted)))
        return real(cut, wanted, *args)

    tool = (programs / "dsd-fme").read_text()
    monkeypatch.setattr(export, "extract", extract)
    args = ["listen", "440", "--data", str(programs), "--out", str(out)]
    assert cli.main(args) == 1
    assert "1 failed" in capsys.readouterr().err
    assert len(list(out.glob("*.mp3"))) == 2
    assert len(log) == 3
    assert cli.main([*args[:2], "440.03", *args[2:]]) == 0
    assert [freq for _, freq in log[3:]] == [[HZ + 30000], [HZ, HZ + 30000], [HZ + 30000]]
    assert len(list(out.glob("*.mp3"))) == 6
    assert len((out / "calls.jsonl").read_text().splitlines()) == 12
    assert "failed" not in (out / "calls.csv").read_text()
    assert cli.main(args) == 0
    assert len(log) == 6


def test_resume_after_interruption_keeps_finished_recording(programs, monkeypatch):
    import airsweeper.listen as export

    out = programs / "result"
    gen = replace(generators()["dmr"], make=f.make_dmr_base)
    iq = mix([Placement(gen, HZ, 22)], HZ, RATE, 3, np.random.default_rng(2))
    for stem in ("a", "b"):
        write_scene(programs / "recordings", stem, iq, HZ, RATE)
    real = export.extract
    seen = []

    def interrupt(cut, *args):
        seen.append(cut.data)
        if len(seen) == 2:
            raise KeyboardInterrupt
        return real(cut, *args)

    monkeypatch.setattr(export, "extract", interrupt)
    args = ["listen", "440", "--data", str(programs), "--out", str(out)]
    assert cli.main(args) == 0
    assert len(list(out.glob("*.mp3"))) == 1
    assert not list(out.glob(".listen-*"))
    assert cli.main(args) == 0
    assert len(seen) == 3 and seen[0] != seen[1] == seen[2]
    assert len(list(out.glob("*.mp3"))) == 2
    assert len((out / "calls.jsonl").read_text().splitlines()) == 4


def test_missing_tool_precedes_reading(programs, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(programs))
    (programs / "ffmpeg").unlink()
    assert (
        cli.main(
            [
                "listen",
                "440",
                "--in",
                str(programs / "missing"),
                "--out",
                str(programs / "out"),
                "--data",
                str(programs),
            ]
        )
        == 1
    )
    assert "ffmpeg" in capsys.readouterr().err
    assert not (programs / "listen.sqlite").exists()


def test_noise_does_not_run_decoder(programs):
    _tool(programs, "dsd-fme", "raise SystemExit(3)")
    write_scene(
        programs / "recordings", "a", mix([], HZ, RATE, 5, np.random.default_rng(2)), HZ, RATE
    )
    out = programs / "result"
    assert cli.main(["listen", "440", "--data", str(programs), "--out", str(out)]) == 0
    assert not (out / "calls.jsonl").read_bytes()


def test_checked_positions_only():
    for mode, (good, bad) in made.reports().items():
        [fix] = checked(mode, good)
        assert fix.latitude == fix.longitude == 0
        assert not list(checked(mode, bad))
        assert not list(checked(mode, "GPS: (0, 0);"))


def test_aprs_cli(tmp_path):
    iq = mix([Placement(generators()["aprs"], HZ, 30)], HZ, RATE, 12, np.random.default_rng(1))
    write_scene(tmp_path / "recordings", "a", iq, HZ, RATE)
    out = tmp_path / "result"
    assert (
        cli.main(["listen", "440", "--mode", "aprs", "--data", str(tmp_path), "--out", str(out)])
        == 0
    )
    data = json.loads((out / "positions.geojson").read_text())
    assert data["features"] and all(
        f["geometry"]["coordinates"] == [0, 0] for f in data["features"]
    )
    assert (out / "positions.jsonl").read_text().count("\n") == len(data["features"])


@pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("dsd-fme", "ffmpeg", "c2enc")),
    reason="optional voice tools",
)
def test_m17_codec2_round_trip(tmp_path):
    encoded = subprocess.run(
        ["c2enc", "3200", "-", "-"], input=made.test_pcm(), capture_output=True, check=True
    ).stdout
    iq = made.m17_audio(encoded)
    write_scene(tmp_path / "recordings", "a", iq, HZ, RATE)
    out = tmp_path / "result"
    assert cli.main(["listen", "440", "--data", str(tmp_path), "--out", str(out)]) == 0
    [file] = out.glob("*.mp3")
    pcm = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(file), "-f", "s16le", "-"],
        check=True,
        capture_output=True,
    ).stdout
    assert len(pcm) > 2 * 8000 and np.std(np.frombuffer(pcm, "<i2")) > 10


def test_freedv_1600_codec2_loopback():
    """Exercise the optional open modem and codec without an off-air speech fixture."""
    import ctypes as c
    from ctypes.util import find_library

    library = find_library("codec2")
    if not library:
        pytest.skip("optional libcodec2")
    api = c.CDLL(library)
    api.freedv_open.restype = c.c_void_p
    tx = c.c_void_p(api.freedv_open(0))  # FREEDV_MODE_1600
    rx = c.c_void_p(api.freedv_open(0))
    assert tx and rx
    try:
        size = api.freedv_get_n_speech_samples(tx)
        count = api.freedv_get_n_nom_modem_samples(tx)
        pcm = np.frombuffer(made.test_pcm(), "<i2")
        modem = bytearray()
        for first in range(0, len(pcm) - size + 1, size):
            frame = (c.c_short * count)()
            speech = (c.c_short * size).from_buffer_copy(pcm[first : first + size])
            api.freedv_tx(tx, frame, speech)
            modem.extend(bytes(frame))
        received = bytearray()
        at = 0
        while (n := api.freedv_nin(rx)) > 0 and at + 2 * n <= len(modem):
            out = (c.c_short * api.freedv_get_n_max_speech_samples(rx))()
            used = api.freedv_rx(rx, out, (c.c_short * n).from_buffer(modem, at))
            if api.freedv_get_sync(rx):
                received.extend(bytes(out)[: 2 * used])
            at += 2 * n
        assert len(received) > 16000 and np.std(np.frombuffer(received, "<i2")) > 10
    finally:
        api.freedv_close(tx)
        api.freedv_close(rx)


def test_existing_shared_output_stops_before_reading(programs, capsys):
    out = programs / "shared calls"
    out.mkdir()
    out.chmod(0o755)
    assert cli.main(["listen", "440", "--out", str(out), "--data", str(programs)]) == 1
    err = capsys.readouterr().err
    assert "chmod 700" in err and str(out) in err
    assert out.stat().st_mode & 0o777 == 0o755
    assert not list(out.iterdir()) and not (programs / "listen.sqlite").exists()


def test_equal_aprs_packets_keep_both_receptions_once():
    from airsweeper.listen.positions import aprs
    from airsweeper.synth import hdlc

    data = hdlc.ax25("APZTST", "TEST1", 3, 0xF0, b"!0000.00N/00000.00E-TEST1")
    packet = hdlc.frame(data)
    bits = np.concatenate(
        [np.tile(hdlc.FLAG, 12), packet, hdlc.FLAG, packet, np.tile(hdlc.FLAG, 3)]
    )
    burst = hdlc.bell202(np.random.default_rng(2), bits)
    hits = list(aprs(np.pad(burst, (5 * RATE, RATE))))
    assert len(hits) == 2
    assert hits[1].sample - hits[0].sample > RATE // 20


@pytest.mark.parametrize("reverse", [False, True])
def test_gapless_change_keeps_both_inputs_and_dates(reverse):
    rng = np.random.default_rng(15)
    dmr = f.make_dmr_base(rng, 3)
    # Start at the preamble, without the usual synthetic lead or tail.
    m17 = f.make_m17(rng, 4)[RATE // 10 : 31 * RATE // 10]
    parts = [("dmr", dmr), ("m17", m17)]
    if reverse:
        parts.reverse()
    iq = np.concatenate([x for _, x in parts])
    calls = list(transmissions(iq, "auto"))
    assert [c.mode for c in calls] == [m for m, _ in parts]
    first, second = calls
    assert first.first == 0 and first.stop >= 3 * RATE
    assert second.first <= 3 * RATE and second.stop == 6 * RATE
    assert first.onset == pytest.approx(0, abs=RATE // 100)
    assert second.onset == pytest.approx(3 * RATE, abs=RATE // 20)


def test_incidental_sync_does_not_split_checked_voice():
    iq = f.make_m17(np.random.default_rng(23), 6)
    # The last probe also has a few matches to the DMR slot grid.
    assert {g.mode for g in recognise(iq[4 * RATE :])} == {"dmr", "m17"}
    assert [(t.mode, t.stop) for t in transmissions(iq, "auto")] == [("m17", iq.size)]


def _continuous(mode, seconds, seed):
    rng = np.random.default_rng(seed)
    offset = RATE // 10 if mode in {"m17", "dstar"} else 0
    return MODES[mode](rng, seconds + 1)[offset : offset + seconds * RATE]


@pytest.mark.parametrize("first", MODES)
def test_short_then_long_without_a_gap(first):
    short = _continuous(first, 1, 12)
    for second in MODES:
        if first == second:
            continue
        iq = np.concatenate([short, _continuous(second, 4, 31)])
        calls = list(transmissions(iq, "auto"))
        assert [c.mode for c in calls] == [first, second], (first, second, calls)
        assert calls[0].stop >= RATE >= calls[1].first
        assert calls[1].onset == pytest.approx(RATE, abs=RATE // 5)


@pytest.mark.parametrize("modes", [["m17", "dmr", "nxdn48"], ["ysf", "dmr", "ysf"]])
def test_three_calls_in_one_probe(modes):
    iq = np.concatenate([_continuous(mode, 1, 7) for mode in modes])
    calls = list(transmissions(iq, "auto"))
    assert [c.mode for c in calls] == modes
    for i, call in enumerate(calls):
        assert call.first <= i * RATE and call.stop >= (i + 1) * RATE


@pytest.mark.parametrize("mode", MODES)
def test_sustained_call(mode):
    iq = _continuous(mode, 8, 23)
    assert [(t.mode, t.first, t.stop) for t in transmissions(iq, "auto")] == [(mode, 0, iq.size)]


def test_noise_has_no_calls():
    iq = mix([], HZ, RATE, 8, np.random.default_rng(33), noise_rms=0.4)
    assert not list(transmissions(iq, "auto"))


@pytest.mark.parametrize("second", ["dmr", "p25-1"])
def test_dpmr_last_sync_has_no_room_for_its_channel_code(second):
    # The last sync falls 26 ms before the change. The channel code 80 ms
    # later would be read from an unrelated waveform.
    iq = np.concatenate([_continuous("dpmr", 1, 5), _continuous(second, 4, 11)])
    assert [c.mode for c in transmissions(iq, "auto")] == ["dpmr", second]


@pytest.mark.parametrize("retry", [False, True])
def test_database_audio_survives_data_toggle_and_retry(programs, retry):
    import sqlite3
    from contextlib import closing

    write_scene(
        programs / "recordings", "sample", f.make_dmr_base(np.random.default_rng(2), 2), HZ, RATE
    )
    out = programs / "result"
    path = out / "listen.db"
    args = ["listen", "440", "--data", str(programs), "--out", str(out), "--database", str(path)]
    tool = (programs / "dsd-fme").read_text()
    if retry:
        _tool(programs, "dsd-fme", "raise SystemExit(3)")
        assert cli.main(args) == 1
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT status FROM calls").fetchall() == [("failed",)]
        (programs / "dsd-fme").write_text(tool)
    assert cli.main(args) == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT status FROM calls ORDER BY slot").fetchall() == [
            ("audio",),
            ("encrypted-skip",),
        ]
        [saved] = list(out.glob("*.mp3"))
        if retry:
            _tool(programs, "dsd-fme", "raise SystemExit(3)")
            assert cli.main([*args, "--save-data"]) == 1
            assert list(out.glob("*.mp3")) == [saved]
            assert db.execute("select status from calls order by slot").fetchall() == [
                ("audio",),
                ("encrypted-skip",),
            ]
            (programs / "dsd-fme").write_text(tool)
        for extra in (["--save-data"], []):
            assert cli.main([*args, *extra]) == 0
            assert list(out.glob("*.mp3")) == [saved]
            assert db.execute("SELECT count(*) FROM calls").fetchone() == (2,)


def test_database_later_end_of_same_call(programs):
    import sqlite3
    from contextlib import closing

    write_scene(
        programs / "recordings", "sample", f.make_dmr_base(np.random.default_rng(2), 4), HZ, RATE
    )
    out = programs / "out"
    db = out / "result.db"
    args = ["listen", "440", "--data", str(programs), "--out", str(out), "--database", str(db)]
    assert cli.main([*args, "--to", "2026-01-01T00:00:02Z"]) == 0
    [first] = list(out.glob("*.mp3"))
    _tool(
        programs,
        "ffmpeg",
        "import sys,pathlib\npathlib.Path(sys.argv[-1]).write_bytes(b'longer output')",
    )
    for _ in range(2):
        assert cli.main(args) == 0
        with closing(sqlite3.connect(db)) as con:
            assert con.execute("select count(*) from recordings").fetchone() == (1,)
            assert con.execute("select count(*) from calls").fetchone() == (2,)
            [(file,)] = con.execute("select mp3 from calls where mp3 is not null").fetchall()
            assert Path(file).read_bytes() == b"longer output"
        assert len(list(out.glob("*.mp3"))) == 2
        assert first.read_bytes() == b"encoded"


def test_database_replaces_changed_input_only_after_success(tmp_path, monkeypatch):
    from airsweeper import listen
    from airsweeper.listen_readers import ReaderError

    root = tmp_path / "recordings"
    meta = write_scene(root, "source", np.zeros(2 * RATE, np.complex64), HZ, RATE)
    data = root / meta.file
    header = root / "source.sigmf-meta"
    db = tmp_path / "out" / "listen.db"
    args = [
        "listen",
        "440",
        "--data",
        str(tmp_path),
        "--out",
        str(db.parent),
        "--database",
        str(db),
        "--mode",
        "ax25",
        "--save-data",
    ]
    attempts = []

    def decode(cut, *args, **kwargs):
        attempts.append(cut.scale)
        if len(attempts) == 2:
            raise ReaderError("test")
        if len(attempts) == 4:
            return listen.Batch()
        return listen.Batch(
            messages=[
                {
                    "mode": "ax25",
                    "frequency_hz": HZ,
                    "utc": cut.start.isoformat(),
                    "sample_offset": 0,
                    "decoded": {"frame_hex": f"{len(attempts):02x}"},
                    "passed": True,
                    "check": "generated",
                }
            ]
        )

    monkeypatch.setattr(listen, "decode_channel", decode)

    def values():
        from contextlib import closing

        with closing(sqlite3.connect(db)) as con:
            return list(con.execute("select recording,hex(raw) from messages"))

    assert cli.main(args) == 0
    assert values() == [(1, "01")]
    archive = tmp_path / "archive"
    shutil.copyfile(data, archive)
    data.unlink()
    data.symlink_to(archive)
    assert cli.main(args) == 0
    assert len(attempts) == 1
    old = archive.stat()
    with archive.open("r+b") as stream:
        stream.write(b"xyz")
    os.utime(archive, ns=(old.st_atime_ns, old.st_mtime_ns + 1000000000))
    assert cli.main(args) == 1
    assert values() == [(1, "01")]
    assert cli.main(args) == 0
    assert values() == [(1, "03")]
    doc = json.loads(header.read_text())
    doc["global"]["airsweeper:scale"] = 2 * doc["global"].get("airsweeper:scale", 1)
    header.write_text(json.dumps(doc))
    assert cli.main(args) == 0
    assert len(attempts) == 4 and attempts[-1] != attempts[0]
    assert not values()
    assert cli.main(args) == 0 and len(attempts) == 4


def test_dsd_frames_on_recording_clock(monkeypatch):
    from airsweeper import listen_dmr
    from airsweeper.listen.decoder import Call, _locate
    from airsweeper.listen.positions import Fix
    from airsweeper.listen.sync import Transmission

    iq = np.ones(20 * RATE, np.complex64)
    tx = Transmission(2 * RATE, 19 * RATE, 3 * RATE, "dmr")
    header = {"type": "voice link header", "source": 1, "destination": 2}
    point = {"latitude": 0.0, "longitude": 0.0}
    rows = [(4, "RS", header), (4.36, "RS", header), (7, "CRC", point), (9, "CRC", point)]
    monkeypatch.setattr(listen_dmr, "read", lambda data, rate: (rows, None))
    calls, fixes = _locate(
        tx,
        iq,
        [Call(None, tx.onset, 2, 1, "2", "1")],
        [Fix("dmr-lrrp", 0, 0), Fix("dmr-lrrp", 1, 1)],
    )
    assert calls[0].sample == 6 * RATE and calls[0].basis == "link"
    assert [tx.onset + v.sample for v in fixes[:2]] == [9 * RATE, 11 * RATE]
    assert fixes[2].window == 16


def test_carrier_before_m17():
    burst = f.make_m17(np.random.default_rng(2), 3)
    iq = np.r_[np.ones(4 * RATE, np.complex64), burst]
    [tx] = transmissions(iq, "m17")
    assert tx.onset == pytest.approx(4 * RATE, abs=RATE // 2)


@pytest.mark.parametrize(
    ("mode", "neo", "expected"), [("ysf", True, 2), ("auto", True, 2), ("ysf", False, 1)]
)
def test_fusion_short_fragments(programs, monkeypatch, mode, neo, expected):
    """The FME writer can omit a playable short fragment that Neo retains."""
    body = """import sys, wave
from pathlib import Path
assert "-fy" in sys.argv and "-P" in sys.argv
Path("events").touch()
calls = Path(sys.argv[sys.argv.index("-7")+1])
calls.mkdir(exist_ok=True)
with wave.open("input.wav","rb") as source:
    for i in range(COUNT):
        with wave.open(str(calls / f"{i}_TGT_2_SRC_1.wav"),"wb") as out:
            out.setparams((1,2,8000,0,"NONE",""))
            out.writeframes(source.readframes(800*(i+1)))
"""
    _tool(programs, "dsd-fme", body.replace("COUNT", "1"))
    monkeypatch.setenv("PATH", str(programs))
    if neo:
        _tool(programs, "dsd-neo", body.replace("COUNT", "2"))
    iq = _continuous("ysf", 2, 7)
    write_scene(Folder(programs).recordings, "demo", iq, HZ, RATE)
    out = programs / "result"
    args = ["listen", "440", "--mode", mode, "--data", str(programs), "--out", str(out)]
    assert cli.main(args) == 0
    assert len(list(out.glob("*.mp3"))) == expected


@pytest.mark.parametrize("encrypted", [False, True])
def test_nxdn48_accepts_idas_sync(programs, encrypted):
    """Type D uses the same demodulator but dsd-fme reports IDAS on every sync."""
    _tool(
        programs,
        "dsd-fme",
        """import sys, wave
from pathlib import Path
assert sys.argv[1] == "-fi"
print("Sync: +IDAS Voice\\n" * 24)
Path("events").touch()
Path("calls").mkdir()
with wave.open("input.wav", "rb") as source, wave.open("calls/test_TGT_2_SRC_1.wav", "wb") as call:
    call.setparams((1, 2, 8000, 0, "NONE", ""))
    call.writeframes(source.readframes(8000))
"""
        + ('Path("events").write_text("TGT: 2; SRC: 1; ENC;")' if encrypted else ""),
    )
    iq = f.make_nxdn(np.random.default_rng(5), 2)
    write_scene(Folder(programs).recordings, "demo", iq, HZ, RATE)
    out = programs / "result"
    args = ["listen", "440", "--mode", "nxdn48", "--data", str(programs), "--out", str(out)]
    assert cli.main(args) == 0
    assert len(list(out.glob("*.mp3"))) == int(not encrypted)
