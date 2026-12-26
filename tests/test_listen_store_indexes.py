"""Additive indexes preserve a version-two listen store and its query paths."""

import sqlite3
from contextlib import closing

from airsweeper import listen_conversations, listen_store


def _plan(db, sql, parameters):
    return [
        row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", parameters) if row[3] is not None
    ]


def test_writable_open_reindexes_version_two_store(tmp_path):
    path = tmp_path / "listen.db"
    recording = {"path": "fixture"}
    event = {
        "utc": "2025-01-01T00:00:00Z",
        "frequency_hz": 10,
        "mode": "example",
        "sample_offset": 3,
    }
    with listen_store.run(path, {}) as (db, run):
        listen_store.write(
            db,
            run,
            tmp_path,
            [
                ("positions", dict(event, passed=True, check="test", latitude=0, longitude=0)),
                ("calls", dict(event, file="fixture.mp3", seconds=2, status="audio")),
            ],
            recording,
        )
        with db:
            db.execute("DROP INDEX IF EXISTS position_call")
            db.execute("DROP INDEX IF EXISTS message_link")

    with closing(listen_store._open(path, read_only=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name IN ('position_call', 'message_link')"
        ).fetchone()
        assert tuple(db.execute("SELECT message, call FROM positions").fetchone()) == (1, 1)

    with listen_store.run(path, {}) as (db, _):
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert tuple(db.execute("SELECT message, call FROM positions").fetchone()) == (1, 1)
        reset = _plan(
            db,
            """UPDATE positions SET call=NULL WHERE call IN (SELECT id FROM calls
            WHERE recording=? AND frequency_hz=? AND decoder=? AND sample_offset>=? AND sample_offset<?)""",
            (1, 10, "example", 0, 4),
        )
        assert any("SEARCH positions " in step and "(call=?)" in step for step in reset), (
            "position reset does not search by call"
        )
        db.setconfig(sqlite3.SQLITE_DBCONFIG_TRIGGER_EQP, True)
        delete = _plan(db, "DELETE FROM calls WHERE id=?", (1,))
        assert any("SEARCH positions " in step and "(call=?)" in step for step in delete), (
            "call deletion does not search positions by call"
        )
        assert any(
            "SEARCH messages " in step and "(recording=? AND frequency_hz=?" in step
            for step in delete
        ), "call relink does not search messages by recording and frequency"


def test_conversation_rebuild_indexes_copy_reference(tmp_path):
    path = tmp_path / "listen.db"
    with listen_store.run(path, {}) as (db, _):
        pass
    with closing(listen_store._open(path)) as db, db:
        db.execute("DROP INDEX IF EXISTS conversation_member_copy")
    assert listen_conversations.command(["--database", str(path)]) == 0
    with closing(listen_store._open(path, read_only=True)) as db:
        delete = _plan(db, "DELETE FROM calls WHERE id=?", (1,))
        assert any(
            "SEARCH conversation_members " in step and "(copy_of=?)" in step for step in delete
        ), "call deletion does not search conversation members by copy reference"
