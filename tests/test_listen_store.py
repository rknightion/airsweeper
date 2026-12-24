"""Private store through listen using generated samples and invented report rows."""

import csv
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import numpy as np
import pytest

from airsweeper import cli, listen_store
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement, mix, write_scene


def test_database_opt_in(tmp_path):
    hz = 440_000_000
    iq = mix([Placement(generators()["aprs"], hz, 30)], hz, 50000, 12, np.random.default_rng(1))
    write_scene(tmp_path / "recordings", "a", iq, hz, 50000)
    dest = tmp_path / "result"
    path = dest / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        "aprs",
        "--data",
        str(tmp_path),
        "--out",
        str(dest),
        "--database",
        str(path),
    ]
    assert cli.main(args) == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM messages").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM positions").fetchone() == (0,)
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
    assert path.stat().st_mode & 0o077 == 0
    assert not list(dest.glob("*.jsonl"))
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        n = db.execute("SELECT count(*) FROM positions").fetchone()[0]
        assert n and db.execute("SELECT count(*) FROM messages WHERE passed=1").fetchone() == (n,)
    out = tmp_path / "fixes"
    assert (
        cli.main(
            [
                "listen",
                "query",
                "--database",
                str(path),
                "--format",
                "geojson",
                "--output",
                str(out),
            ]
        )
        == 0
    )
    features = json.loads(out.read_text())["features"]
    assert len(features) == n and all(f["geometry"]["coordinates"] == [0, 0] for f in features)


def test_import_and_query(tmp_path):
    path = tmp_path / "listen.db"
    row = {
        "recording": "generated",
        "mode": "sample",
        "frequency_hz": 440000000,
        "utc": "2025-01-01T00:00:00Z",
        "decoded": {"text": "synthetic", "frame_hex": "ab"},
        "passed": True,
        "check": "test",
    }
    (tmp_path / "messages.jsonl").write_text(json.dumps(row) + "\n")
    (tmp_path / "calls.csv").write_text(
        "recording,mode,mhz,utc,file,status\ngenerated,test,440,2025-01-01T00:00:01Z,a.mp3,audio\n"
    )
    args = ["listen", "import", "--database", str(path), str(tmp_path)]
    assert cli.main(args) == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM messages").fetchone() == (0,)
    with ThreadPoolExecutor(3) as pool:
        assert (
            list(pool.map(lambda _: listen_store.command([*args[1:], "--save-data"]), range(6)))
            == [0] * 6
        )
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT raw FROM messages").fetchall() == [(b"\xab",)]
        assert db.execute("SELECT count(*) FROM calls").fetchone() == (1,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    out = tmp_path / "report"
    args = [
        "listen",
        "query",
        "--database",
        str(path),
        "--mhz",
        "440",
        "--protocol",
        "sample",
        "--text",
        "the",
        "--from",
        row["utc"],
        "--format",
        "csv",
        "--output",
        str(out),
    ]
    assert cli.main(args) == 0
    with out.open() as f:
        assert [r["text"] for r in csv.DictReader(f)] == ["synthetic"]
    assert cli.main(args) == 1


def test_reject_unchecked_and_public(tmp_path):
    path = tmp_path / "private" / "listen.db"
    row = {
        "utc": "2025-01-01T00:00:00Z",
        "mode": "test",
        "latitude": 0,
        "longitude": 0,
        "frequency_hz": 10,
        "passed": False,
    }
    with listen_store.run(path, {}) as (db, ident):
        with pytest.raises(ValueError, match="clear data"):
            listen_store.write(db, ident, tmp_path, [("positions", row)])
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
    path.chmod(0o644)
    assert cli.main(["listen", "query", "--database", str(path)]) == 1


def test_checked_fields():
    from airsweeper import listen_fields as read
    from airsweeper.synth import fourfsk, trunking

    rng = np.random.default_rng(3)
    x = trunking.make_mpt1327(rng, 1)
    messages = list(read.mpt(x, 48000))
    assert len(messages) >= 7
    assert all(row["type"] == "aloha" for _, row in messages)
    assert not list(read.mpt(rng.permutation(x), 48000))
    assert not list(read.mpt(x * np.exp(2j * np.pi * np.arange(len(x)) / 4), 48000))
    assert read.mpt_word(trunking.mpt_address(rng) ^ 1, False) is None
    info = fourfsk.csbk(49, np.zeros(64, np.uint8))
    encoded = fourfsk.bptc(info).reshape(-1, 2)
    dibits = 2 * encoded[:, 0] + encoded[:, 1]
    row = read.dmr(dibits, 3)
    assert row and row["opcode"] == 49 and row["slot"] == 1
    info[17] ^= 1
    bad = fourfsk.bptc(info).reshape(-1, 2)
    assert read.dmr(2 * bad[:, 0] + bad[:, 1], 3) is None
    assert read.page("POCSAG512: Address:  1 Function: 2 Alpha: test")["text"] == "test"
    assert read.page("FLEX|1600/2|0|1|NUM|example")["type"] == "NUM"


def test_adjacent_carrier():
    from airsweeper.listen_fields import am_channel

    t = np.arange(50000) / 50000
    envelope = 1 + 0.3 * np.sin(2 * np.pi * 1200 * t)
    x = am_channel(envelope, 50000)
    y = am_channel(envelope * np.exp(2j * np.pi * 23800 * t), 50000)
    assert np.std(abs(x[200:-200])) > 0.2
    assert np.std(abs(y[200:-200])) < 0.001


@pytest.mark.parametrize("mode", ["mpt", "telemetry-4fsk"])
def test_narrow_packets(mode, tmp_path):
    from airsweeper.synth import telemetry, trunking

    hz = 440_000_000
    rng = np.random.default_rng(9)
    iq = (trunking.make_mpt1327 if mode == "mpt" else telemetry.four_level)(rng, 3)
    write_scene(tmp_path / "recordings", "demo", iq, hz, 48000)
    path = tmp_path / "results" / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        mode,
        "--data",
        str(tmp_path),
        "--out",
        str(path.parent),
        "--database",
        str(path),
    ]
    assert cli.main(args) == 1
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
        with closing(sqlite3.connect(path)) as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM messages WHERE protocol=? AND passed=1 AND length(raw)>0",
                    (mode,),
                ).fetchone()[0]
                > 10
            )
            assert (
                db.execute("SELECT count(*) FROM messages").fetchone()
                == db.execute("SELECT count(DISTINCT utc) FROM messages").fetchone()
            )


def test_concurrent_fresh_connections(tmp_path):
    import subprocess
    import sys

    script = """import sys,time
from pathlib import Path
from airsweeper import listen_store
folder=Path(sys.argv[1])
for i in range(3):
    (folder/f"{i}-{sys.argv[2]}.ready").touch()
    end=time.monotonic()+20
    while len(list(folder.glob(f"{i}-*.ready")))<8:
        assert time.monotonic()<end
        time.sleep(.002)
    with listen_store.run(folder/f"{i}.db",{}):
        pass
"""
    jobs = [
        subprocess.Popen([sys.executable, "-c", script, str(tmp_path), str(i)]) for i in range(8)
    ]
    try:
        assert [p.wait(timeout=40) for p in jobs] == [0] * 8
    finally:
        for p in jobs:
            if p.poll() is None:
                p.kill()
                p.wait()
    for i in range(3):
        with closing(sqlite3.connect(tmp_path / f"{i}.db")) as db:
            assert db.execute("select count(*) from runs where result='ok'").fetchone() == (8,)


def test_kill_between_content_and_checkpoint(tmp_path):
    import subprocess
    import sys

    script = """import os,signal,sys
from pathlib import Path
from airsweeper import listen_store as store

path=Path(sys.argv[1])
row=dict(mode='test',frequency_hz=100,utc="2025-01-01T00:00:00Z",status="audio",file="a.mp3")
with store.run(path,{}) as state:
    if sys.argv[2]=='kill':
        def interrupt(sql):
            if "INTO progress" in sql:
                os.kill(os.getpid(),signal.SIGKILL)
        state[0].set_trace_callback(interrupt)
    store.save_batch(state,path.parent,dict(path="generated"),"retry",dict(messages=[],positions=[],calls=[row]))
"""
    path = tmp_path / "test.db"
    (tmp_path / "a.mp3").write_bytes(b"encoded")
    for step, n in (("kill", 0), ("retry", 1), ("again", 1)):
        result = subprocess.run(
            [sys.executable, "-c", script, str(path), step], check=False, timeout=15
        )
        assert result.returncode == (-9 if step == "kill" else 0)
        with closing(sqlite3.connect(path)) as db:
            for table in ("calls", "progress"):
                assert db.execute(f"select count(*) from {table}").fetchone() == (n,)
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert len(list(tmp_path.glob("*.mp3"))) == 1


def test_moved_and_same_named_recordings(tmp_path):
    path = tmp_path / "database"
    data = {
        "recording": "identical-name",
        "utc": "2025-01-01T00:00:00Z",
        "frequency_hz": 10000,
        "mode": "sample",
        "file": "record.mp3",
        "slot": 1,
        "status": "audio",
    }
    folders = [tmp_path / name for name in ("a", "b", "moved")]
    for folder, checksum in zip(folders, ("a", "b", "a"), strict=True):
        folder.mkdir()
        (folder / "calls.jsonl").write_text(
            json.dumps(dict(data, recording_checksum=checksum)) + "\n"
        )
    assert cli.main(["listen", "import", "--database", str(path), *map(str, folders)]) == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("select count(*) from recordings").fetchone() == (2,)
        assert db.execute("select count(*) from calls").fetchone() == (2,)
        assert {v[0] for v in db.execute("select mp3 from calls")} == {
            str(f / "record.mp3") for f in folders[1:]
        }
    # A legacy report without any capture metadata can only be scoped to its export.
    for folder in folders[:2]:
        (folder / "calls.jsonl").write_text(json.dumps(data) + "\n")
    assert (
        cli.main(
            ["listen", "import", "--database", str(tmp_path / "legacy"), *map(str, folders[:2])]
        )
        == 0
    )
    with closing(sqlite3.connect(tmp_path / "legacy")) as db:
        assert db.execute("select count(*) from calls").fetchone() == (2,)


def test_missing_final_write_is_an_error(tmp_path):
    with (
        pytest.raises(sqlite3.IntegrityError, match="missing run"),
        listen_store.run(tmp_path / "results", {}) as (db, run),
    ):
        db.execute("DELETE FROM runs WHERE id=?", (run,))


def test_replace_range_and_observations(tmp_path):
    recording = {
        "path": "example.zst",
        "fs": 48000,
        "hz": 30000000,
        "start": "2025-01-01T00:00:00Z",
    }
    path = tmp_path / "results.db"
    with listen_store.run(path, {}, program="harvest") as (db, run):
        row = {
            "frequency_hz": 30000000,
            "mode": "example",
            "sample_offset": 10,
            "utc": recording["start"],
        }
        obs = dict(
            row,
            width_hz=1500,
            duration_s=0.01,
            level_db=-48,
            symbol_rate=2400,
            modulation="FSK",
            group_id="example",
            layout="unsigned bytes",
            sync="four octets",
            deviation_hz=1200,
        )
        for _ in range(2):
            with db:
                listen_store.insert(db, run, tmp_path, [("observations", obs)], recording)

        def replay(gen, offsets, first=0, stop=200):
            with db:
                return listen_store.replace(
                    db,
                    run,
                    tmp_path,
                    [
                        (
                            "messages",
                            dict(
                                row,
                                passed=True,
                                check="synthetic",
                                sample_offset=at,
                                decoded={
                                    "text": "some test words",
                                    "frame_hex": "55",
                                    "layout": "one byte",
                                },
                            ),
                        )
                        for at in offsets
                    ],
                    recording,
                    frequency_hz=30000000,
                    decoder="example",
                    generation=gen,
                    first=first,
                    stop=stop,
                )

        def counts(n):
            assert db.execute("select count(*) from messages").fetchone()[0] == n
            assert (
                db.execute("select count(*) from search where search MATCH 'words'").fetchone()[0]
                == n
            )
            assert (
                db.execute("select count(*) from observations where sample_offset=10").fetchone()[0]
                == 1
            )

        replay(1, [10, 110])
        counts(2)
        replay(2, [10, 20, 110])
        counts(3)
        replay(3, [30], stop=110)
        counts(2)
        assert {r[0] for r in db.execute("select sample_offset from messages")} == {30, 110}
        with pytest.raises(ValueError, match="older"):
            replay(2, [20])
        with pytest.raises(ValueError, match="outside"):
            replay(4, [120], stop=100)
        counts(2)
        with pytest.raises(RuntimeError), db:
            replay_rows = [
                (
                    "messages",
                    dict(row, passed=True, check="synthetic", decoded={"text": "new words"}),
                )
            ]
            listen_store.replace(
                db,
                run,
                tmp_path,
                replay_rows,
                recording,
                frequency_hz=30000000,
                decoder="example",
                generation=4,
            )
            raise RuntimeError("queue interrupted")
        counts(2)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_upgrade_and_enrich(tmp_path):
    from pathlib import Path

    path = tmp_path / "store.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(Path(listen_store.__file__).with_suffix(".sql").read_text())
        db.execute("INSERT INTO recordings(path) VALUES('old')")
        db.commit()
    row = {
        "sample_offset": 4,
        "mode": "sample",
        "frequency_hz": 100000000,
        "utc": "2025-01-01T00:00:00Z",
        "passed": True,
        "check": "example",
        "decoded": {"frame_hex": "12", "text": "before", "part": 1},
    }
    path.chmod(0o600)
    with listen_store.run(path, {}) as (db, run):
        with db:
            for fields in (row["decoded"], {"frame_hex": "12", "text": "after"}):
                listen_store.insert(
                    db, run, tmp_path, [("messages", {**row, "decoded": fields})], {"path": "old"}
                )
        assert db.execute("SELECT count(*) FROM recordings").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
        assert (
            db.execute("SELECT count(*) FROM search WHERE search MATCH 'after'").fetchone()[0] == 1
        )
        assert (
            db.execute("SELECT count(*) FROM search WHERE search MATCH 'before'").fetchone()[0] == 0
        )
        assert (
            db.execute("SELECT json_extract(fields,'$.decoded.part') FROM messages").fetchone()[0]
            == 1
        )


def test_matching_capture_metadata_does_not_identify_a_recording(tmp_path):
    first = {
        "start": "2025-01-01T00:00:00Z",
        "hz": 10000,
        "fs": 50000,
        "samples": 50000,
        "radio": "test",
        "path": str(tmp_path / "a"),
    }
    second = dict(first, path=str(tmp_path / "b"))
    assert listen_store.identity(first) != listen_store.identity(second)
    assert listen_store.identity(dict(first, sha256="a")) == listen_store.identity(
        dict(second, sha256="a")
    )


def test_reader_metadata(tmp_path):
    row = {"mode": "dmr", "frequency_hz": 10000, "sample_offset": 22, "utc": "2025-01-01T00:00:00Z"}
    device = {"scheme": "sensor", "value": "0001"}
    measure = {"name": "temperature", "unit": "K", "value": 250.5, "party": device}
    decoded = {
        "parties": [dict(device, role="device")],
        "measurements": [measure],
        "snr_db": 8,
        "decoder": "reader",
        "decoder_version": "v2",
    }
    with listen_store.run(tmp_path / "test.db", {}) as (db, r):
        listen_store.write(
            db,
            r,
            tmp_path,
            [
                ("messages", dict(row, decoded=decoded)),
                ("calls", dict(row, dbfs=-10, source=7, destination=2)),
            ],
            {"path": "test"},
        )
        msg = db.execute("select * from messages").fetchone()
        assert (msg["decoder"], msg["version"], msg["snr"]) == ("reader", "v2", 8)
        assert json.loads(msg["fields"])["measurements"] == [measure]
        data = json.loads(db.execute("select fields from calls").fetchone()[0])
        assert data["level_db"] == -10
        assert data["parties"] == [
            {"scheme": "dmr-radio", "role": "sender", "value": "7"},
            {"scheme": "dmr-group", "role": "group", "value": "2"},
        ]
        for invalid in (
            [measure, measure],
            [dict(measure, value="oops")],
            [dict(measure, party=dict(device, value="other"))],
        ):
            with pytest.raises(ValueError):
                listen_store.write(
                    db,
                    r,
                    tmp_path,
                    [("messages", dict(row, decoded=dict(decoded, measurements=invalid)))],
                    {"path": "test"},
                )


def test_replay_matches_clean_export(tmp_path, monkeypatch):
    """An independent model of the rows, including coincident calls on one slot."""
    import hashlib
    import random
    from datetime import UTC, datetime, timedelta

    from airsweeper import listen
    from airsweeper.listen.sync import Transmission

    rng = random.Random(346)
    hz = 440_000_000
    start = datetime(2025, 1, 1, tzinfo=UTC)
    path = tmp_path / "channel"
    np.ones(4800, np.complex64).tofile(path)
    monkeypatch.setattr(listen, "transmissions", lambda *_: [Transmission(0, 4800, 0, "dmr", True)])
    expected_calls = set()
    expected_messages = set()
    clean, replay = [], []
    for k in range(5):
        source = tmp_path / str(k) / "same.iq"
        source.parent.mkdir()
        source.touch()
        cut = listen.Cut(
            source,
            start,
            48000,
            hz,
            48000,
            "cf32_le",
            1.0,
            0,
            4800,
            (),
            "test",
            source_samples=9600,
        )
        pairs = [(str(i), str(rng.randrange(10))) for i in range(rng.randint(2, 6))]
        encrypted = [listen.Call(None, 0, 0.1, 1, dst, src, encrypted=True) for src, dst in pairs]

        def decode(*_, items=encrypted):
            return items, []

        monkeypatch.setattr(listen, "decode", decode)
        for src, dst in pairs:
            expected_calls.add((str(source), "encrypted-skip", src, dst, 0.1))
        expected_calls.add((str(source), "audio", "7", "3", 1.0))
        expected_calls.add((str(source), "audio", "8", "4", 1.0))
        messages = []
        for j in range(rng.randint(1, 5)):
            messages.append(
                {
                    "utc": (start + timedelta(milliseconds=j)).isoformat(),
                    "mode": "test",
                    "frequency_hz": hz,
                    "sample_offset": j * 48,
                    "passed": True,
                    "check": "test",
                    "decoded": {"text": str(j)},
                }
            )
            expected_messages.add((str(source), str(j)))
        for attempt in range(5):
            rng.shuffle(encrypted)
            batch = listen._channel(cut, hz, path, "dmr", "mp3", listen.Dsd(), None, database=True)
            full = attempt in (0, 3)
            batch.calls.append(
                {
                    "mode": "dmr",
                    "utc": (start + timedelta(seconds=1)).isoformat(),
                    "frequency_hz": hz,
                    "source": "7",
                    "destination": "3",
                    "slot": 1,
                    "seconds": 1.0 if full else 0.5,
                    "file": "test.mp3",
                    "status": "audio",
                }
            )
            overlap = dict(
                batch.calls[-1],
                source="8",
                destination="4",
                slot=2,
                seconds=1.0,
                utc=(start + timedelta(seconds=1.5)).isoformat(),
            )
            if attempt == 0:
                clean.append((cut.recording(), f"{k}/other", vars(listen.Batch(calls=[overlap]))))
            replay.append((cut.recording(), f"{k}/other", vars(listen.Batch(calls=[overlap]))))
            if attempt == 0:
                batch.positions = [
                    {
                        "utc": (start + timedelta(seconds=t)).isoformat(),
                        "format": "dmr-gps",
                        "frequency_hz": hz,
                        "latitude": 0,
                        "longitude": 0,
                    }
                    for t in (1.25, 1.75, 2.25)
                ]
                replay.insert(
                    0,
                    (
                        cut.recording(),
                        f"{k}/position",
                        vars(listen.Batch(positions=batch.positions)),
                    ),
                )
            batch.messages = list(messages if attempt % 2 == 0 else [])
            rng.shuffle(batch.messages)
            batch.data_saved = attempt % 2 == 0
            job = (cut.recording(), f"{k}/{attempt}", vars(batch))
            if attempt == 0:
                clean.append(job)
            replay.append((job[0], job[1], dict(job[2], positions=[])))
    rng.shuffle(replay)
    replay.sort(key=lambda job: not job[2]["positions"])

    def simulate(name, jobs, workers):
        dbfile = tmp_path / name

        def write(job):
            with listen_store.run(dbfile, {}) as writer:
                listen_store.save_batch(writer, tmp_path, *job)

        with ThreadPoolExecutor(workers) as pool:
            list(pool.map(write, jobs))
        with closing(sqlite3.connect(dbfile)) as db:
            calls = db.execute(
                "select path,status,source,destination,c.seconds from calls c join recordings r on c.recording=r.id"
            ).fetchall()
            messages = db.execute(
                "select path,text from messages m join recordings r on m.recording=r.id where text is not null"
            ).fetchall()
            links = db.execute(
                "select c.source,count(*) from positions p left join calls c on p.call=c.id group by c.source"
            ).fetchall()
            assert dict(links) == {None: 5, "7": 5, "8": 5}
            assert len(calls) == len(expected_calls) and set(calls) == expected_calls
            assert len(messages) == len(expected_messages) and set(messages) == expected_messages
            assert db.execute("select count(*) from runs where result='ok'").fetchone() == (
                len(jobs),
            )
            return [sorted(db.execute("select event_key from " + t)) for t in ("calls", "messages")]

    assert simulate("clean.db", clean, 1) == simulate(
        "replay.db", replay + [job for job in replay if not job[2]["positions"]], 5
    )

    # Freeze the loose export key as it was before recording metadata was added.
    out = tmp_path / "old"
    out.mkdir(mode=0o700)
    info = source.stat()
    legacy = f"Cut(data={source!r}, start={start!r}, rate=48000, centre={hz}, width=48000, datatype='cf32_le', scale=1.0, first=0, stop=4800, frames=(), receiver='test')"
    key = hashlib.sha256(
        f"({legacy}, {info.st_size}, {info.st_mtime_ns}, {hz}, 'aprs', 'mp3')".encode()
    ).hexdigest()
    (out / listen.STATE).write_text(json.dumps([key, [], [], []]) + "\n")

    def find_aprs(*_, report, unreadable, required_width):
        assert required_width == 0
        return [(cut, [hz])]

    monkeypatch.setattr(listen, "find", find_aprs)
    monkeypatch.setattr(listen, "extract", lambda *_: pytest.fail("repeated old checkpoint"))
    for _ in range(2):
        listen.listen(listen.Folder(tmp_path), [], out, [hz], "aprs", "mp3", None, None)
    assert len((out / listen.STATE).read_text().splitlines()) == 1


def test_unindexed_protected_pair_upgrade(tmp_path):
    recording = {"path": "generated"}
    row = {
        "mode": "test",
        "utc": "2025-01-01T00:00:00Z",
        "frequency_hz": 1000,
        "encrypted": True,
        "status": "encrypted-skip",
        "slot": 1,
        "source": "1",
        "destination": "2",
    }
    with listen_store.run(tmp_path / "out.db", {}) as (db, run):
        listen_store.write(db, run, tmp_path, [("calls", row)], recording)
        with db:
            db.execute(
                "UPDATE calls SET event_key='legacy',fields=json_remove(fields,'$.event_index')"
            )
        for _ in range(2):
            listen_store.write(
                db,
                run,
                tmp_path,
                [
                    ("calls", dict(row, destination="3")),
                    ("calls", row),
                    ("calls", dict(row, event_index=4)),
                ],
                recording,
            )
        assert db.execute("select count(*) from calls").fetchone()[0] == 3


def test_position_relinks_on_call_change(tmp_path):
    recording = {"path": "a"}
    row = {"utc": "2025-01-01T00:00:00Z", "frequency_hz": 10, "mode": "example", "sample_offset": 3}
    with listen_store.run(tmp_path / "out.db", {}) as (db, r):

        def add(kind, item):
            listen_store.write(db, r, tmp_path, [(kind, item)], recording)

        def link():
            return db.execute("select call from positions").fetchone()[0]

        add("positions", dict(row, passed=True, check="test", latitude=0, longitude=0))
        call = dict(row, file="a.mp3", seconds=2, status="audio")
        add("calls", dict(call, slot=1))
        first = link()
        assert first is not None
        add("calls", dict(call, slot=2))
        assert link() is None
        db.execute("delete from calls where slot=2")
        assert link() == first
        db.execute("update calls set encrypted=1")
        assert link() is None


def test_failed_read_survives_interrupted_repair(tmp_path):
    with listen_store.run(tmp_path / "repair.db", {}) as state:
        db, _ = state
        with db:
            db.execute("INSERT INTO progress VALUES ('input:bad', '{}')")
            db.execute("""CREATE TRIGGER interrupted BEFORE INSERT ON progress
                BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
        batch = {"messages": [], "calls": [], "positions": []}
        with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
            listen_store.save_batch(
                state, tmp_path, {"path": "made-up"}, "retry", batch, clear_fault="input:bad"
            )
        assert [r[0] for r in db.execute("SELECT key FROM progress")] == ["input:bad"]
        db.execute("DROP TRIGGER interrupted")
        listen_store.save_batch(
            state, tmp_path, {"path": "made-up"}, "retry", batch, clear_fault="input:bad"
        )
        assert [r[0] for r in db.execute("SELECT key FROM progress")] == ["retry"]


def test_checked_dmr_position_sources(tmp_path):
    row = {"utc": "2025-01-01T00:00:00Z", "frequency_hz": 1000, "latitude": 0, "longitude": 0}
    with listen_store.run(tmp_path / "db", {}) as store:
        listen_store.save_batch(
            store,
            tmp_path,
            {"path": "test"},
            "demo",
            {
                "messages": [],
                "calls": [],
                "positions": [dict(row, format=f) for f in ("dmr-udt", "dmr-lip")],
            },
        )
        assert [
            tuple(r)
            for r in store[0].execute(
                "select format,check_kind from positions p join messages m on m.id=p.message order by format"
            )
        ] == [("dmr-lip", "USBD CRC-16"), ("dmr-udt", "UDT CRC-16")]


def test_changed_window_preserves_shared_rows_and_rollback(tmp_path):
    from airsweeper import listen_store as store

    first = {
        "frequency_hz": 440000000,
        "mode": "ax25",
        "sample_offset": 100,
        "utc": "2026-01-01T00:00:00Z",
        "decoded": {"frame_hex": "01"},
        "passed": True,
        "check": "example",
    }
    second = {**first, "decoded": {"frame_hex": "02"}}
    with store.run(tmp_path / "shared.db", {}) as state:
        db, _ = state

        def save(checkpoint, *messages):
            store.save_batch(
                state,
                tmp_path,
                {"path": "generated"},
                checkpoint,
                {"calls": [], "positions": [], "messages": list(messages)},
            )

        save("window:a:v1", first, second)
        save("window:b:v1", second)
        with pytest.raises(ValueError, match="unchecked"):
            save("window:a:v2", {**first, "passed": False})
        assert db.execute("select count(*) from messages").fetchone()[0] == 2
        save("window:a:v2")
        assert [row[0] for row in db.execute("select hex(raw) from messages")] == ["02"]
        save("window:b:v2")
        assert db.execute("select count(*) from messages").fetchone()[0] == 0
