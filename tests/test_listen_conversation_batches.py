"""Check the replica writer's SQL boundary without requiring a Docker daemon in CI."""

import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta

from airsweeper.listen_conversations import rebuild


class _Transport:
    """Count insert calls while applying the parameterised SQL with foreign keys enabled."""

    def __init__(self, db, writes):
        self.db = db
        self.writes = writes

    def cursor(self):
        return _Transport(self.db.cursor(), self.writes)

    def close(self):
        self.db.close()

    def _sql(self, sql):
        if sql.startswith("INSERT INTO "):
            self.writes[sql.split()[2]] += 1
        return sql.replace("CREATE OR REPLACE VIEW", "CREATE VIEW").replace("%s", "?")

    def execute(self, sql, parameters=()):
        return self.db.execute(self._sql(sql), parameters)

    def executemany(self, sql, parameters):
        return self.db.executemany(self._sql(sql), parameters)


def test_replica_batches_writes():
    start = datetime(2000, 1, 1, tzinfo=UTC)

    def stamp(second):
        return (start + timedelta(seconds=second)).isoformat()

    # The first receiver's copy is at the end of a batch. The better copy arrives
    # in the next batch, and the final singleton needs a partial batch of its own.
    times = [i * 10 for i in range(499)] + [4990, 4990.05, *range(4992, 5990, 2), 6000]
    with closing(sqlite3.connect(":memory:")) as db, db:
        db.executescript("""PRAGMA foreign_keys=ON;
            CREATE TABLE protocol(id INTEGER PRIMARY KEY,name TEXT);
            CREATE TABLE recording(id INTEGER PRIMARY KEY,radio TEXT);
            CREATE TABLE event(id INTEGER PRIMARY KEY,event_key TEXT,t TEXT,freq_hz INTEGER,
                seconds REAL,fields TEXT,encrypted INTEGER,recording_id INTEGER,protocol_id INTEGER);
            CREATE TABLE call(event_id INTEGER PRIMARY KEY,status TEXT,slot INTEGER,mp3 TEXT,audio_seconds REAL);
            INSERT INTO protocol VALUES (1,'dmr');
            INSERT INTO recording VALUES (1,'first'),(2,'second');""")
        db.executemany(
            "INSERT INTO event VALUES (?,?,?,100000,1,?,0,?,1)",
            [
                (
                    i,
                    f"event-{i}",
                    stamp(second),
                    '{"group":true,"destination":"group","source":"reply"}'
                    if 502 <= i <= 1000
                    else '{"group":true,"destination":"group","source":"first"}',
                    2 if i == 501 else 1,
                )
                for i, second in enumerate(times, 1)
            ],
        )
        db.execute(
            "INSERT INTO call SELECT id,'audio',1,CASE id WHEN 501 THEN 'copy' END,1 FROM event"
        )
        writes = Counter()
        counts = rebuild(_Transport(db, writes), replica=True, overrides=("dmr=3",))
        assert counts == {"calls": 1001, "copies": 1, "group": 501}
        assert db.execute(
            "SELECT half_seconds,total FROM conversation_gaps ORDER BY 1"
        ).fetchall() == [
            (2, 499),
            (18, 499),
            (22, 1),
        ]
        assert db.execute("""SELECT id,start_utc,end_utc,ordinal,call,copy_of,speaker,gap_seconds
            FROM conversation_parts ORDER BY start_utc,id,ordinal""").fetchall() == [
            *[
                (f"event-{i}", stamp(second), stamp(second + 1), 0, i, None, "first", 0)
                for i, second in enumerate(times[:499], 1)
            ],
            ("event-500", stamp(4990), stamp(5989), 0, 500, 501, "first", 0),
            ("event-500", stamp(4990), stamp(5989), 1, 501, None, "first", 0),
            *[
                (
                    "event-500",
                    stamp(4990),
                    stamp(5989),
                    i - 500,
                    i,
                    None,
                    "reply",
                    0.95 if i == 502 else 1,
                )
                for i in range(502, 1001)
            ],
            ("event-1001", stamp(6000), stamp(6001), 0, 1001, None, "first", 0),
        ]
        assert writes["conversations"] <= 3 and writes["conversation_members"] <= 3, (
            "expected at most three write calls per replica table"
        )
