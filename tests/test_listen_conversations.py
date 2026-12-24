"""Generated call events through the private writer and command."""

import json
import shutil
import sqlite3
import subprocess
from contextlib import closing

import pytest

from airsweeper import cli, listen_store


def _calls(folder, *events):
    path = folder / "listen.db"
    with listen_store.run(path, {}) as (db, run):
        for i, (second, fields) in enumerate(events):
            row = {
                "mode": "dmr",
                "frequency_hz": 440000000,
                "seconds": 1,
                "status": "audio",
                "recording": "a",
                "receiver": "a",
                "utc": f"2025-01-01T00:00:{second:02d}Z",
                "event_index": i,
            }
            row.update(fields)
            listen_store.write(db, run, folder, [("calls", row)])
    return ["listen", "conversations", "--database", str(path)]


def _read(folder):
    with closing(sqlite3.connect(folder / "listen.db")) as db:
        assert not db.execute("pragma foreign_key_check").fetchall()
        return db.execute("""SELECT reason,uncertain,group_concat(call,',') FROM
          (SELECT g.*,m.call FROM conversations g JOIN conversation_members m
            ON m.conversation=g.id ORDER BY g.id,m.ordinal)
          GROUP BY id ORDER BY min(call)""").fetchall()


def test_routes_and_rebuild(tmp_path):
    a = {
        "system_id": "test",
        "slot": 1,
        "colour": 0,
        "group": True,
        "destination": "one",
        "source": "left",
    }
    b = dict(a, destination="two")
    reply = dict(a, source="right", frequency_hz=441000000)
    late = {"slot": 1, "colour": 0}
    args = _calls(
        tmp_path,
        (0, a),
        (0, b),
        (2, reply),
        (2, b),
        (3, late),
        (4, dict(a, slot=2)),
        (5, dict(a, colour=1)),
        (7, a),
        (9, dict(a, system_id="other")),
        (10, late),
    )
    for _ in range(2):
        assert cli.main(args) == 0
        assert _read(tmp_path) == [
            ("group", 1, "1,3"),
            ("group", 1, "2,4"),
            ("channel and access", 1, "5"),
            ("group", 1, "6"),
            ("group", 1, "7"),
            ("group", 1, "8"),
            ("group", 1, "9"),
            ("channel and access", 1, "10"),
        ]


def test_network_reference_and_private_radios(tmp_path):
    a = {"system_id": "net", "call_id": 0, "mode": "tetra", "slot": 1}
    b = {"source": "a", "destination": "b", "group": False}
    args = _calls(
        tmp_path,
        (0, a),
        (1, dict(a, frequency_hz=441000000)),
        (2, dict(a, call_id=1)),
        (3, dict(a, slot=2)),
        (4, b),
        (6, dict(b, source="b", destination="a")),
        (8, dict(b, source="c")),
        (9, dict(b, frequency_hz=441000000)),
    )
    assert cli.main(args) == 0
    assert _read(tmp_path) == [
        ("call identifier", 0, "1,2"),
        ("call identifier", 0, "3"),
        ("call identifier", 0, "4"),
        ("private", 1, "5,6"),
        ("private", 1, "7"),
        ("private", 1, "8"),
    ]


def test_tone_copy_and_phrase(tmp_path):
    a = {"mode": "nfm", "ctcss_hz": 100, "snr_db": 3, "file": "a.mp3"}
    b = {"mode": "nfm", "dcs_code": "023", "inverted": False}
    args = _calls(
        tmp_path,
        (0, a),
        (
            0,
            dict(
                a,
                receiver="b",
                recording="b",
                utc="2025-01-01T00:00:00.050Z",
                snr_db=15,
                file="b.mp3",
            ),
        ),
        (5, a),
        (6, dict(a, ctcss_hz=110)),
        (7, b),
        (8, dict(b, inverted=True)),
        (9, {"mode": "nfm"}),
        (10, {"mode": "am"}),
    )
    assert cli.main(args) == 0
    assert _read(tmp_path) == [
        ("channel and tone", 1, "1,2,3"),
        ("channel and tone", 1, "4"),
        ("channel and tone", 1, "5"),
        ("channel and tone", 1, "6"),
        ("channel", 1, "7"),
        ("channel", 1, "8"),
    ]
    with closing(sqlite3.connect(tmp_path / "listen.db")) as db:
        db.execute("CREATE VIEW transcript_document AS SELECT 1 AS call,'Example phrase' AS text")
        db.execute("""CREATE VIEW transcript_speakers AS SELECT conversation,call,'voice A' AS label,
            'test' AS method FROM conversation_members WHERE call=3""")
        db.commit()
    out = tmp_path / "results"
    assert cli.main([*args, "--words", "example", "--output", str(out)]) == 0
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert [(r["call"], r["copy_of"], r["gap_seconds"]) for r in rows] == [
        (1, 2, 0),
        (2, None, 0),
        (3, None, 3.95),
    ]
    assert rows[2]["speaker"] == "voice A"
    assert rows[2]["utc"] == "2025-01-01T00:00:05.000000Z"
    assert not out.stat().st_mode & 0o077


def test_render_shortens_gap_and_preserves_original(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is not installed")
    single = tmp_path / "single.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-i",
            "pipe:0",
            str(single),
        ],
        input=bytes(32000),
        check=True,
        timeout=10,
    )
    data = single.read_bytes()
    a = {"mode": "usb", "file": single.name}
    args = _calls(tmp_path, (0, a), (8, a))
    assert cli.main(args) == 0
    with closing(sqlite3.connect(tmp_path / "listen.db")) as db:
        key = db.execute("SELECT id FROM conversations").fetchone()[0]
    out = tmp_path / "conversation.mp3"
    assert cli.main([*args, "--play", key, "--output", str(out)]) == 0
    pcm = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(out), "-f", "s16le", "pipe:1"],
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert 3 <= len(pcm.stdout) / 32000 < 3.2
    assert single.read_bytes() == data


def test_list_without_transcripts_and_replacement(tmp_path):
    args = _calls(
        tmp_path,
        (0, {"source": "left", "destination": "group", "group": True}),
        (2, {"source": "right", "destination": "group", "group": True}),
    )
    assert cli.main(args) == 0
    output = tmp_path / "parts"
    assert cli.main([*args, "--list", "--output", str(output)]) == 0
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert [(r["speaker"], r["version"], r["gap_seconds"]) for r in rows] == [
        ("left", 3, 0),
        ("right", 3, 1),
    ]
    assert rows[0]["id"] == rows[1]["id"]
    with listen_store.run(tmp_path / "listen.db", {}) as (db, _), db:
        db.execute("DELETE FROM calls WHERE id=1")
    assert cli.main(args) == 0
    assert _read(tmp_path) == [("group", 1, "2")]


def test_missing_audio_keeps_paths_private(tmp_path, capsys):
    import pytest

    args = _calls(tmp_path, (0, {"mode": "am", "file": "missing-recording.mp3"}))
    assert cli.main(args) == 0
    with closing(sqlite3.connect(tmp_path / "listen.db")) as db:
        key = db.execute("SELECT id FROM conversations").fetchone()[0]
    out = tmp_path / "out.mp3"
    with pytest.raises(SystemExit) as error:
        cli.main([*args, "--play", key, "--output", str(out)])
    assert error.value.code == 2
    assert not out.exists()
    assert "missing-recording" not in capsys.readouterr().err


def test_automatic_import_and_harvest_resume(tmp_path):
    path = tmp_path / "listen.db"
    (tmp_path / "calls.csv").write_text(
        "recording,mode,mhz,utc,file,status,seconds\n"
        "generated,am,440,2025-01-01T00:00:01Z,a.mp3,audio,1\n"
        "generated,am,440,2025-01-01T00:00:03Z,b.mp3,audio,1\n"
    )
    for _ in range(2):
        assert cli.main(["listen", "import", "--database", str(path), str(tmp_path)]) == 0
        assert _read(tmp_path) == [("channel", 1, "1,2")]
    import pytest

    with pytest.raises(InterruptedError), listen_store.run(path, {}, program="harvest") as (db, _):
        with db:
            db.execute("DELETE FROM calls WHERE id=1")
        raise InterruptedError
    for _ in range(2):
        with listen_store.run(path, {"backfill": True}, program="harvest"):
            pass
        assert _read(tmp_path) == [("channel", 1, "2")]
        with closing(sqlite3.connect(path)) as db:
            assert (
                db.execute("SELECT id FROM conversations").fetchall()
                == db.execute("SELECT event_key FROM calls").fetchall()
            )


def test_dcs_equivalent_readings_and_measured_gaps(tmp_path):
    a = {
        "mode": "business-fm",
        "dcs_code": "023",
        "inverted": False,
        "alternatives": [{"code": "125", "inverted": True}],
    }
    b = {
        "mode": "business-fm",
        "dcs_code": "125",
        "inverted": True,
        "alternatives": [{"code": "023", "inverted": False}],
    }
    marine = {"mode": "marine-fm"}
    args = _calls(
        tmp_path,
        (0, a),
        (7, b),
        (8, dict(b, alternatives=[])),
        (15, a),
        (20, marine),
        (29, marine),
        (39, marine),
    )
    assert cli.main(args) == 0
    assert _read(tmp_path) == [
        ("channel and tone", 1, "1,2"),
        ("channel and tone", 1, "3"),
        ("channel and tone", 1, "4"),
        ("channel", 1, "5,6"),
        ("channel", 1, "7"),
    ]


def test_measure_all_gaps_then_regroup(tmp_path, capsys):
    args = _calls(tmp_path, (0, {}), (2, {}), (8, {}), (20, {"recording": "other"}))
    assert cli.main(args) == 0
    assert _read(tmp_path) == [("channel", 1, "1,2"), ("channel", 1, "3"), ("channel", 1, "4")]
    capsys.readouterr()
    assert cli.main([*args, "--gaps"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(r["through_s"], r["count"]) for r in rows] == [(1, 1), (5, 1)]
    assert cli.main([*args, "--gap", "dmr=5"]) == 0
    with listen_store.run(tmp_path / "listen.db", {}, program="harvest"):
        pass
    assert _read(tmp_path) == [("channel", 1, "1,2,3"), ("channel", 1, "4")]
    with closing(sqlite3.connect(tmp_path / "listen.db")) as db:
        assert db.execute("select sum(total) from conversation_gaps").fetchone() == (2,)
