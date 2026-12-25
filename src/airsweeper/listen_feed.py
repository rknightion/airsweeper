"""Publish a compact browser snapshot of an append-only, recording-at-a-time export."""

import argparse
import fcntl
import importlib
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from airsweeper import listen_conversations

_SCHEMA = """
CREATE TABLE recordings(id INTEGER PRIMARY KEY, radio, seconds);
CREATE TABLE calls(id INTEGER PRIMARY KEY,event_key,recording,utc,frequency_hz,protocol,status,
 slot,seconds,source,destination,encrypted,mp3,fields,hidden);
CREATE INDEX chronological ON calls(utc,event_key);
CREATE TABLE messages(id INTEGER PRIMARY KEY,recording,utc,frequency_hz,protocol,passed,encrypted,text,fields);
CREATE INDEX matching ON messages(recording,frequency_hz,utc);
CREATE TABLE feed(refreshed TEXT);
CREATE TABLE documents(call INTEGER PRIMARY KEY,text TEXT);
CREATE VIEW transcript_document AS SELECT * FROM documents;
"""
_BATCH = 256


class Reader:
    """Each SELECT runs to completion before any destination work or pause."""

    def __init__(self, db):
        self.db = db
        self.longest = 0.0
        self.reads = 0

    def read(self, sql, params=()):
        time.sleep(0.003)
        start = time.monotonic()
        self.db.set_progress_handler(lambda: int(time.monotonic() - start > 0.25), 1000)
        try:
            with closing(self.db.execute(sql, params)) as cursor:
                return cursor.fetchall()
        finally:
            self.db.set_progress_handler(None, 0)
            self.reads += 1
            self.longest = max(self.longest, time.monotonic() - start)


def _quiet(name, root):
    if not name:
        return False
    path = Path(name).resolve(strict=True)
    if not path.is_relative_to(root) or path.suffix != ".mp3":
        raise ValueError("audio outside the selected folder")
    sf = importlib.import_module("soundfile")
    with sf.SoundFile(path) as clip:
        # Keep even one audible burst. Peak below -50 dBFS throughout is near silence.
        return all(abs(block).max() < 10 ** (-50 / 20) for block in clip.blocks(blocksize=8192))


def _notes(reader, db, recording, hz, start, seconds):
    # Bound the index walk itself. Filtering in SQL before LIMIT could scan
    # millions of rejected frames. Include the final millisecond for julianday.
    stop = (
        (datetime.fromisoformat(start) + timedelta(seconds=seconds or 0, milliseconds=1))
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )
    utc, mid = start, -1
    while True:
        rows = reader.read(
            """SELECT id,recording,utc,frequency_hz,protocol,passed,encrypted,text,
            CASE WHEN text IS NOT NULL THEN fields END FROM messages INDEXED BY message_frequency
            WHERE frequency_hz=? AND (utc,id)>(?,?) AND utc<=? ORDER BY utc,id LIMIT ?""",
            (hz, utc, mid, stop, _BATCH),
        )
        db.executemany(
            "INSERT OR IGNORE INTO messages VALUES(?,?,?,?,?,?,?,?,?)",
            (r for r in rows if r[1] == recording and r[5] == 1 and not r[6] and r[7] is not None),
        )
        if len(rows) < _BATCH:
            break
        mid, _, utc = rows[-1][:3]


def _recording(reader, db, recording, root):
    hz, utc, cid = -1, "", -1
    while True:
        rows = reader.read(
            """SELECT id,event_key,recording,utc,frequency_hz,protocol,status,slot,seconds,
            source,destination,encrypted,mp3,fields FROM calls INDEXED BY call_link
            WHERE recording=? AND (frequency_hz,utc,id)>(?,?,?)
            ORDER BY frequency_hz,utc,id LIMIT ?""",
            (recording, hz, utc, cid, _BATCH),
        )
        for row in rows:
            cid, _, _, utc, hz, _, _, _, seconds, _, _, encrypted, name, _ = row
            hidden = (seconds is not None and seconds < 0.7) or (
                not encrypted and _quiet(name, root)
            )
            db.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*row, hidden))
            _notes(reader, db, recording, hz, utc, seconds)
        if len(rows) < _BATCH:
            break


def _documents(reader, db):
    views = {r[0] for r in reader.read("SELECT name FROM sqlite_schema WHERE type='view'")}
    if "transcript_document" not in views:
        return
    db.execute("DELETE FROM documents")
    for low, high in db.execute("SELECT min(id),max(id) FROM calls GROUP BY id/128"):
        keys = reader.read("SELECT id,event_key FROM calls WHERE id BETWEEN ? AND ?", (low, high))
        expected = dict(
            db.execute("SELECT id,event_key FROM calls WHERE id BETWEEN ? AND ?", (low, high))
        )
        if any(expected.get(i) != key for i, key in keys):
            raise ValueError("transcript copy does not match the call store")
        rows = reader.read(
            "SELECT call,text FROM transcript_document WHERE call BETWEEN ? AND ?", (low, high)
        )
        db.executemany("INSERT INTO documents VALUES(?,?)", rows)
        if "automatic_document" in views:
            # Restrict before grouping. The full automatic view aggregates the entire store.
            rows = reader.read(
                """SELECT call,'automatic, may contain mistakes'||char(10)||
                group_concat(model||' ('||version||') '||text,char(10)) FROM
                (SELECT * FROM automatic_transcripts WHERE call BETWEEN ? AND ?
                AND failure IS NULL AND text IS NOT NULL ORDER BY call,priority,run DESC,model,version)
                GROUP BY call""",
                (low, high),
            )
            db.executemany("INSERT OR REPLACE INTO documents VALUES(?,?)", rows)


def _update(reader, db, root, speech):
    db.execute("PRAGMA foreign_keys=ON")
    fresh = not db.execute("PRAGMA user_version").fetchone()[0]
    if fresh:
        db.executescript(_SCHEMA + "PRAGMA user_version=1;")
    last = db.execute("SELECT coalesce(max(id),0) FROM recordings").fetchone()[0]
    end = reader.read("SELECT coalesce(max(id),0) FROM recordings")[0][0]
    if end < last:
        raise ValueError("source no longer append-only")
    changed = fresh or last < end
    while last < end:
        rows = reader.read(
            "SELECT id,radio,seconds FROM recordings WHERE id>? AND id<=? ORDER BY id LIMIT ?",
            (last, end, _BATCH),
        )
        if not rows:
            raise ValueError("recording disappeared")
        for row in rows:
            last = row[0]
            db.execute("INSERT INTO recordings VALUES(?,?,?)", row)
            _recording(reader, db, last, root)
    _documents(speech, db)
    if changed:
        listen_conversations.rebuild(db)
    db.execute("CREATE INDEX IF NOT EXISTS newest ON conversations(start_utc DESC,id)")
    db.execute("DELETE FROM feed")
    db.execute("INSERT INTO feed VALUES(?)", (datetime.now(UTC).isoformat(),))
    db.commit()


def publish(source, output, audio, transcripts=None):
    """Own the output exclusively. Never open the source for writing or checkpoint it."""
    if output.parent.stat().st_mode & 0o077 or output.resolve() == source.resolve():
        raise ValueError("choose a separate private folder for the snapshot")
    if output.is_symlink() or (transcripts and transcripts.resolve() == output.resolve()):
        raise ValueError("choose a dedicated snapshot path")
    with output.with_name(output.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(dir=output.parent) as folder:
            stage = Path(folder) / "snapshot.db"
            stage.touch(mode=0o600)
            if output.exists():
                shutil.copyfile(output, stage)
            with ExitStack() as stack:

                def open_reader(path):
                    live = stack.enter_context(
                        closing(
                            sqlite3.connect(
                                path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.1
                            )
                        )
                    )
                    live.execute("PRAGMA query_only=ON")
                    return Reader(live)

                reader = open_reader(source)
                speech = open_reader(transcripts) if transcripts else reader
                db = stack.enter_context(closing(sqlite3.connect(stage)))
                if (
                    output.exists()
                    and not db.execute("SELECT 1 FROM sqlite_schema WHERE name='feed'").fetchone()
                ):
                    raise ValueError("output is not a browser snapshot")
                _update(reader, db, audio.resolve(strict=True), speech)
            os.replace(stage, output)
            print(f"{reader.reads} reads, longest {reader.longest:.4f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("audio", type=Path)
    parser.add_argument(
        "--transcripts",
        type=Path,
        help="separate listen copy with matching call IDs and event keys",
    )
    args = parser.parse_args()
    publish(args.source, args.output, args.audio, args.transcripts)
