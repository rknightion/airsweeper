"""Synthetic amateur moments through the private channel and SQLite writer."""

import hashlib
import json
from datetime import UTC, datetime

import numpy as np
import pytest

from airsweeper import listen_store
from airsweeper.listen import decode_channel
from airsweeper.listen.recordings import Cut
from airsweeper.synth import amateur


def _decode(folder, x, mode, rate=12000):
    hz = 28000000
    cut = Cut(
        folder / "unused",
        datetime(2026, 1, 1, tzinfo=UTC),
        rate,
        hz,
        len(x),
        "ci8",
        128,
        123,
        None,
        (),
    )
    return decode_channel(cut, hz, x, mode, work=folder, channel_rate=rate)


@pytest.mark.parametrize("mode", ["cw", "rtty", "psk31"])
def test_unchecked_text(tmp_path, mode):
    rng = np.random.default_rng(1)
    x = getattr(amateur, mode)(rng, 12)
    batch = _decode(tmp_path, x, mode)
    assert not batch.messages
    with listen_store.run(tmp_path / "private.db", {}) as store:
        for _ in range(2):
            listen_store.save_batch(store, tmp_path, {"path": "unused"}, "one", vars(batch))
        [(offset, fields)] = store[0].execute("select sample_offset,fields from observations")
        data = json.loads(fields)
        assert offset == 123 and not data["passed"]
        assert "CQ CQ DE" in data["decoded"]["text"]
        assert data["measurements"][0]["value"] == {"cw": 25, "rtty": 45.45, "psk31": 31.25}[mode]
    assert not _decode(tmp_path, rng.permutation(x), mode).observations


@pytest.mark.parametrize(
    ("make", "variant", "rate"),
    [
        (amateur.sstv, "martin-m1", 12000),
        (amateur.sstv_lower, "scottie-s1", 12000),
        (amateur.sstv_on_fm, "martin-m1", 48000),
    ],
)
def test_picture(tmp_path, make, variant, rate):
    x = make(np.random.default_rng(5), 116)
    assert not _decode(tmp_path, x[: 10 * rate], "sstv", rate).observations
    [row] = _decode(tmp_path, x, "sstv", rate).observations
    data = row["decoded"]
    assert data["variant"] == variant
    blob = (tmp_path / data["file"]).read_bytes()
    assert hashlib.sha256(blob).hexdigest() == data["sha256"]
    assert blob.startswith(b"P6\n320 256\n255\n")
    assert len(blob.split(b"\n", 3)[3]) == 320 * 256 * 3


def test_weak_slot_to_store(tmp_path, monkeypatch):
    from airsweeper.listen_readers import ReaderError
    from tests.test_listen import _tool

    monkeypatch.setenv("PATH", str(tmp_path))
    x = amateur.ft8(np.random.default_rng(3), 15)
    _tool(
        tmp_path,
        "jt9",
        """import sys,wave
assert sys.argv[1]=='-8' and sys.argv[-1]=='260101_000000.wav'
with wave.open(sys.argv[-1]) as f:
    assert f.getframerate()==12000 and f.getnframes()==180000
print('000000 -10 0.2 1500 ~ TEST1 TEST1')
print('000000 -11 0.1 1300 ~ TEST1 TEST1')
print('000000 -11 0.1 1400 ~ ???')
print('000000 -11 0.1 1400 ~ !')
""",
    )
    batch = _decode(tmp_path, x, "ft8")
    with listen_store.run(tmp_path / "private.db", {}) as store:
        for _ in range(2):
            listen_store.save_batch(store, tmp_path, {"path": "unused"}, "one", vars(batch))
        assert (
            store[0]
            .execute("select count(*) from messages where text='TEST1 TEST1' and passed=1")
            .fetchone()[0]
            == 2
        )
    _tool(tmp_path, "jt9", "raise SystemExit(1)")
    with pytest.raises(ReaderError):
        _decode(tmp_path, x, "ft8")


def test_reciprocal_reports(tmp_path, monkeypatch):
    from tests.test_listen import _tool

    monkeypatch.setenv("PATH", str(tmp_path))
    _tool(
        tmp_path,
        "jt9",
        """import sys
if sys.argv[-1].endswith('000000.wav'):
    print('000000 -10 0.2 1500 ~ 0A0XX 0B0XX -12')
else:
    print('000015 -11 0.1 1300 ~ 0B0XX 0A0XX R-17')
""",
    )
    rows = _decode(tmp_path, amateur.ft8(np.random.default_rng(3), 30), "ft8").messages
    assert rows[1]["decoded"]["contact_slots"] == [
        "2026-01-01T00:00:00+00:00",
        "2026-01-01T00:00:15+00:00",
    ]
    assert rows[1]["decoded"]["report"] == "R-17"
    assert rows[1]["decoded"]["parties"][0] == {
        "scheme": "callsign",
        "role": "sender",
        "value": "0A0XX",
    }


def test_repeater_ident(tmp_path):
    rng = np.random.default_rng(1)
    x = amateur.repeater_ident(rng, 12)
    [row] = _decode(tmp_path, x, "cw-fm").observations
    assert "CQ CQ DE" in row["decoded"]["text"]
    assert row["decoded"]["measurements"][-1]["value"] == pytest.approx(850, abs=1)
    shifted = x * np.exp(2j * np.pi * 0.4 * np.arange(len(x))).astype("c8")
    assert not _decode(tmp_path, shifted, "cw-fm").observations


@pytest.mark.parametrize("mode", ["cw", "cw-fm", "rtty", "psk31"])
def test_noise(tmp_path, mode):
    rng = np.random.default_rng(45)
    x = rng.normal(size=(120000, 2)).astype("f4").view("c8").ravel()
    assert not _decode(tmp_path, x, mode).observations


@pytest.mark.parametrize(("code", "height"), [(8, 240), (99, 256)])
def test_chroma_raster(tmp_path, code, height):
    x = amateur.colour_test(code)
    [row] = _decode(tmp_path, x, "sstv").observations
    data = row["decoded"]
    assert data["vis"] == code
    pixels = np.frombuffer((tmp_path / data["file"]).read_bytes().split(b"\n", 3)[3], "u1")
    assert pixels.size == height * 320 * 3
    assert np.mean(abs(pixels.astype(float) - 128) < 3) > 0.98


def test_benchmark_modem(tmp_path, monkeypatch):
    from airsweeper.listen_readers import ReaderError
    from tests.test_listen import _tool

    monkeypatch.setenv("PATH", str(tmp_path))
    x = amateur.psk31(np.random.default_rng(1), 12)[::2].copy()
    _tool(
        tmp_path,
        "fldigi-benchmark",
        """import sys,wave
from pathlib import Path
if '--version' in sys.argv:
    print('fldigi 4.2.10')
else:
    assert sys.argv[sys.argv.index('--benchmark-modem')+1]=='60'
    with wave.open(sys.argv[sys.argv.index('--benchmark-input')+1]) as f:
        assert f.getframerate()==8000 and f.getnframes()==48000
    Path(sys.argv[-1]).write_text('CQ CQ DE TEST1')
""",
    )
    [row] = _decode(tmp_path, x, "psk63").observations
    assert row["decoded"]["text"] == "CQ CQ DE TEST1"
    assert not row["passed"] and row["decoded"]["printable_fraction"] == 1
    _tool(tmp_path, "fldigi-benchmark", "print('fldigi 4.0')")
    with pytest.raises(ReaderError):
        _decode(tmp_path, x, "psk63")


def test_ardop_checked_payload(tmp_path, monkeypatch):
    from tests.test_listen import _tool

    monkeypatch.setenv("PATH", str(tmp_path))
    _tool(
        tmp_path,
        "ardopcf",
        """import sys
assert '--decodewav' in sys.argv
for result in ('FAIL','PASS'):
    print('[DecodeFrame] Frame: 4FSK.500.100.E Decode '+result+',  Quality= 100,  RS fixed 0 (of 8 max).')
    print('[RXO 21] 4 bytes of data as hex values:')
    print('54 45 53 54 ')
""",
    )
    [row] = _decode(tmp_path, amateur.cw(np.random.default_rng(3), 3), "ardop").messages
    assert row["decoded"]["text"] == "TEST"
    assert row["decoded"]["session"] == "21"


def test_extra_packet_rate(tmp_path, monkeypatch):
    from airsweeper.synth import hdlc
    from tests.test_listen import _tool

    monkeypatch.setenv("PATH", str(tmp_path))
    raw = hdlc.ax25("TEST2", "TEST1", 3, 240, b"TEST")
    _tool(
        tmp_path,
        "atest",
        f"""import sys
assert sys.argv[1:6]==['-B','300','-h','-F','0']
print('DECODED[1] 0:01.234 test')
print('U frame UI, length = {len(raw)}')
print('  000:  {raw[:16].hex(" ")}  ....')
print('  010:  {raw[16:].hex(" ")}  ....')
""",
    )
    [row] = _decode(tmp_path, amateur.cw(np.random.default_rng(3), 3), "packet-300").messages
    assert row["decoded"]["frame_hex"] == raw.hex()
    assert row["decoded"]["parties"][0]["role"] == "sender"
    assert row["sample_offset"] == 123 + round(12000 * 1.234)


def test_picture_cli(tmp_path):
    import sqlite3
    from contextlib import closing

    from scipy import signal

    from airsweeper import cli
    from airsweeper.synth.scene import write_scene

    iq = signal.resample_poly(amateur.colour_test(8), 4, 1)
    write_scene(tmp_path / "recordings", "test", iq, 440000000, 48000)
    out = tmp_path / "private"
    db = out / "listen.db"
    for _ in range(2):
        assert (
            cli.main(
                [
                    "listen",
                    "440",
                    "--data",
                    str(tmp_path),
                    "--out",
                    str(out),
                    "--database",
                    str(db),
                    "--mode",
                    "sstv",
                    "--save-data",
                ]
            )
            == 0
        )
    with closing(sqlite3.connect(db)) as conn:
        [(fields,)] = conn.execute("select fields from observations")
    data = json.loads(fields)["decoded"]
    picture = out / data["file"]
    assert picture.stat().st_mode & 0o077 == 0
    assert hashlib.sha256(picture.read_bytes()).hexdigest() == data["sha256"]


@pytest.mark.parametrize(
    ("mode", "make", "rate"),
    [("feldhell", amateur.feldhell, 11760 * 2), ("atv-625-am", amateur.television, 8000000)],
)
def test_raster_clock(tmp_path, mode, make, rate):
    x = make()
    if mode == "feldhell":
        x = np.repeat(x, 2)
    [row] = _decode(tmp_path, x, mode, rate).observations
    assert not row["passed"]
    assert row["decoded"]["height_px"] == (28 if mode == "feldhell" else 288)
    assert not _decode(tmp_path, np.random.default_rng(3).permutation(x), mode, rate).observations


def test_js8_adapter(tmp_path, monkeypatch):
    from tests.test_listen import _tool

    monkeypatch.setenv("PATH", str(tmp_path))
    _tool(
        tmp_path,
        "js8",
        """import sys
assert sys.argv[1:4]==['-8','-b','A']
print('000000 -10  0.0 1500 A  aabbccddeeff         2')
""",
    )
    _tool(
        tmp_path,
        "python3",
        """import sys,json
assert 'aabbccddeeff' in sys.stdin.readline()
print(json.dumps(dict(text="TEST",frame_hex="00"*9,thread=2,variant="Js8FrameData")))
""",
    )
    [row] = _decode(tmp_path, amateur.ft8(np.random.default_rng(4), 15), "js8").messages
    assert row["decoded"]["text"] == "TEST"
    assert row["decoded"]["thread"] == 2
    assert row["decoded"]["slot_utc"] == "2026-01-01T00:00:00+00:00"


def test_datv_tables(tmp_path, monkeypatch):
    from airsweeper.listen_amateur import _programme
    from tests.test_listen import _tool

    pat, pmt = amateur.datv_tables()
    for i in (13, 188 + 16):
        broken = bytearray(pat + pmt)
        broken[i] ^= 1
        assert _programme(bytes(broken)) is None
    monkeypatch.setenv("PATH", str(tmp_path))
    _tool(
        tmp_path,
        "leandvb",
        f"""import sys
assert sys.argv[1:]==["--f32","-f","250000","--sr","125000","--cr","1/2"]
assert len(sys.stdin.buffer.read())==250000*8
sys.stdout.buffer.write({pat + pmt!r})
""",
    )
    _tool(tmp_path, "ffmpeg", "import sys\nsys.stdout.buffer.write(bytes(320*240*3))")
    [row] = _decode(tmp_path, np.zeros(250000, dtype="c8"), "datv-dvbs-125", 250000).messages
    assert row["decoded"]["tracks"] == [{"pid": 256, "stream_type": 2}]
    assert (tmp_path / row["decoded"]["file"]).is_file()


@pytest.mark.parametrize("mode", ["ardop", "packet-300", "packet-38400"])
def test_minute_boundary(tmp_path, monkeypatch, mode):
    from airsweeper.synth import hdlc
    from tests.test_listen import _tool

    # Require the whole generated burst. Also include frames on either side
    # that an overlapping pair of calls can both see.
    raw = hdlc.ax25("TEST2", "TEST1", 3, 240, b"TEST")
    monkeypatch.setenv("PATH", str(tmp_path))
    _tool(
        tmp_path,
        "ardopcf" if mode == "ardop" else "atest",
        f"""import wave
import numpy as np
with wave.open("input.wav") as f:
    samples = np.frombuffer(f.readframes(f.getnframes()), "<i2")
    rate = f.getframerate()
for run in np.split(np.flatnonzero(abs(samples)>1000),np.flatnonzero(np.diff(np.flatnonzero(abs(samples)>1000))>rate//2)+1):
    if len(run) and run[-1]-run[0]>rate*1.95:
        end=round((run[-1]+1)/rate,1)
        if {mode == "ardop"}:
            print(f"input.wav: {{end:.3f}} sec ({{end:.3f}})")
            print("[DecodeFrame] Frame: 4FSK.500.100.E Decode PASS,  Quality= 100,  RS fixed 0 (of 8 max).")
            print("[RXO 21] 4 bytes of data as hex values:\\n54 45 53 54 ")
        else:
            print(f"DECODED[1] 0:{{end:.3f}} test")
            print("U frame UI, length = {len(raw)}")
            print("  000:  {raw[:16].hex(" ")}  ....")
            print("  010:  {raw[16:].hex(" ")}  ....")
""",
    )
    rate = 12000
    x = np.zeros(68 * rate, "c8")
    for start in (55, 59, 63):
        x[start * rate : (start + 2) * rate] = np.exp(0.25j * np.arange(2 * rate))
    rows = _decode(tmp_path, x, mode).messages
    assert [r["sample_offset"] - 123 for r in rows] == [s * rate for s in (57, 61, 65)]


def test_atomic_picture(tmp_path, monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from airsweeper.listen_amateur import _save_picture

    opened, release = Event(), Event()
    pixels = np.zeros((12, 12, 3), "u1")
    original = os.fchmod

    def pause(fd, mode):
        original(fd, mode)
        if not opened.is_set():
            opened.set()
            assert release.wait(5)

    monkeypatch.setattr(os, "fchmod", pause)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(_save_picture, tmp_path, pixels)
        try:
            assert opened.wait(5)
            second = _save_picture(tmp_path, pixels)
        finally:
            release.set()
        assert first.result() == second
    assert [p.name for p in tmp_path.iterdir()] == [second["file"]]


def test_text_across_boundary(tmp_path):
    x = np.zeros(24 * 12000, "c8")
    x[6 * 12000 : 18 * 12000] = amateur.rtty(np.random.default_rng(3), 12)
    rows = _decode(tmp_path, x, "rtty").observations
    assert any("CQ CQ DE" in r["decoded"]["text"] for r in rows)


def test_sstv_owns_header_before_window_end(tmp_path):
    x = np.concatenate((np.zeros(119 * 12000, "c8"), amateur.colour_test(8)))
    [row] = _decode(tmp_path, x, "sstv").observations
    assert row["decoded"]["variant"] == "robot-36"
    assert (row["sample_offset"] - 123) / 12000 == pytest.approx(119, abs=0.005)


def test_slot_spans_relative_minute(monkeypatch):
    from airsweeper import listen_amateur

    slots = []

    def collect(audio, slot, mode, hz):
        slots.append((slot, len(audio)))
        return ["000000 -10 0.2 1500 ~ TEST1 TEST1"]

    monkeypatch.setattr(listen_amateur, "_run", collect)
    start = datetime(2026, 1, 1, 0, 0, 7, tzinfo=UTC)
    x = amateur.ft8(np.random.default_rng(3), 69)
    rows = list(listen_amateur.read(x, 12000, "ft8", start=start, hz=28074000))
    assert [r[0] for r in rows] == [8, 23, 38, 53]
    assert slots == [(start.timestamp() + offset, 180000) for offset in (8, 23, 38, 53)]
