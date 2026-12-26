"""Extend a frozen browser snapshot from the accepted results of one shared plan."""

import argparse
import csv
import fcntl
import json
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from airsweeper import listen_conversations, listen_feed
from airsweeper.harvest import overlay
from airsweeper.harvest.bundles import immutable, sha


def _jobs(path):
    jobs = {}
    with path.open() as rows:
        for plan, ordinal, attempt, legacy, digest in csv.reader(rows):
            if not re.fullmatch("[0-9a-f]{64}", plan) or not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("invalid plan or digest")
            index = int(ordinal)
            if (
                index <= 0
                or index in jobs
                or bool(attempt) == bool(legacy)
                or int(attempt or legacy) <= 0
            ):
                raise ValueError("ambiguous result")
            jobs[index] = (plan, int(attempt or 0), int(legacy or 0), digest)
    if len({job[0] for job in jobs.values()}) != 1:
        raise ValueError("expected one plan")
    return jobs


def _seed(db, jobs, legacy):
    ids = [rid for _, _, rid, _ in jobs.values() if rid]
    if sorted(ids) != [r[0] for r in db.execute("SELECT id FROM recordings ORDER BY id")]:
        raise ValueError("legacy recordings do not match the seed")
    db.executescript("""
        CREATE TABLE accepted(ordinal INTEGER PRIMARY KEY,plan,attempt,legacy,digest);
        CREATE UNIQUE INDEX one_call ON calls(event_key);
        ALTER TABLE calls ADD COLUMN cleaned INTEGER DEFAULT 0;
    """)
    for cid, audio in db.execute(
        "SELECT id,mp3 FROM calls WHERE mp3 IS NOT NULL AND NOT encrypted"
    ):
        path = legacy / "audio" / Path(audio).name
        db.execute("UPDATE calls SET mp3=? WHERE id=?", (str(path), cid))


def _append(db, folder, digest, layers=None):
    if not layers and sha(folder / "manifest.json") != digest:
        raise ValueError("unaccepted result")
    with immutable(layers[0][0] if layers else folder / "harvest.db") as src:
        if layers:
            overlay.project(src, layers)
        [(rid, radio, seconds)] = src.execute("SELECT id,radio,seconds FROM recordings")
        rec = db.execute(
            "INSERT INTO recordings(radio,seconds) VALUES(?,?)", (radio, seconds)
        ).lastrowid
        seen = set()
        for row in src.execute(
            """SELECT event_key,utc,frequency_hz,protocol,status,slot,seconds,
               source,destination,encrypted,mp3,fields FROM calls WHERE recording=?""",
            (rid,),
        ):
            key, utc, hz, mode, status, slot, duration, sender, dest, encrypted, name, fields = row
            audio = None
            if name and not encrypted:
                audio = Path(name) if layers else folder / "audio" / Path(name).name
            hidden = duration is not None and duration < 0.7
            if audio and not hidden:
                hidden = listen_feed._quiet(audio, folder if layers else folder / "audio")
            db.execute(
                """INSERT INTO calls VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
                (
                    key,
                    rec,
                    utc,
                    hz,
                    mode,
                    status,
                    slot,
                    duration,
                    sender,
                    dest,
                    encrypted,
                    str(audio) if audio else None,
                    fields,
                    hidden,
                ),
            )
            stop = (
                (datetime.fromisoformat(utc) + timedelta(seconds=duration or 0, milliseconds=1))
                .isoformat(timespec="microseconds")
                .replace("+00:00", "Z")
            )
            index = "" if layers else "INDEXED BY message_frequency"
            for mid, *note in src.execute(
                f"""SELECT id,utc,frequency_hz,protocol,passed,encrypted,text,fields
                    FROM messages {index} WHERE frequency_hz=? AND utc BETWEEN ? AND ?
                    AND recording=? AND passed=1 AND NOT encrypted AND text IS NOT NULL""",
                (hz, utc, stop, rid),
            ):
                if mid not in seen:
                    db.execute("INSERT INTO messages VALUES(NULL,?,?,?,?,?,?,?,?)", (rec, *note))
                    seen.add(mid)


def _refresh_documents(db, transcripts):
    db.execute("DELETE FROM documents WHERE call IN (SELECT id FROM calls WHERE encrypted)")
    if transcripts is None:
        return
    db.execute("ATTACH DATABASE ? AS speech", (transcripts.resolve().as_uri() + "?mode=ro",))
    views = {
        row[0] for row in db.execute("SELECT name FROM speech.sqlite_schema WHERE type='view'")
    }
    # Use the source's published view for warning, ordering and reviewed fallback.
    # Its numeric IDs identify documents only inside that source.
    join, text = "", "NULL"
    if "automatic_document" in views:
        join, text = "LEFT JOIN speech.automatic_document d ON d.call=s.id", "d.text"
    elif "transcript_document" in views:
        join, text = "LEFT JOIN speech.transcript_document d ON d.call=s.id", "d.text"
    # A source call without a current document withdraws any older text for that
    # key. Calls outside the source are not touched.
    db.execute(f"""INSERT OR REPLACE INTO documents
        SELECT c.id,CASE WHEN NOT s.encrypted THEN {text} END FROM calls c
        JOIN speech.calls s ON c.event_key=s.event_key {join} WHERE NOT c.encrypted""")
    db.execute("DELETE FROM documents WHERE text IS NULL")


def _mark_publication(db, sources, waiting):
    # Name the published results, not the time or the part of the accepted list
    # still waiting. Include documents because they can change without new audio.
    revision = sha256()
    recordings = 0
    for source in sources:
        revision.update(json.dumps(source, sort_keys=True).encode() + b"\n")
        recordings += 1
    revision.update(b"\n")
    for document in db.execute("SELECT call,text FROM documents ORDER BY call"):
        revision.update(json.dumps(document).encode() + b"\n")
    db.execute("""CREATE TABLE IF NOT EXISTS shared_publication(
        recordings INTEGER NOT NULL, waiting INTEGER NOT NULL, revision TEXT NOT NULL)""")
    db.execute("DELETE FROM shared_publication")
    db.execute(
        "INSERT INTO shared_publication VALUES(?,?,?)", (recordings, waiting, revision.hexdigest())
    )
    db.execute("UPDATE feed SET refreshed=?", (datetime.now(UTC).isoformat(),))


def _rebuild(index, seed, output, root, legacy, transcripts):
    jobs = json.loads(index.read_bytes())["recordings"]
    if seed.resolve() == output.resolve() or len({job["ordinal"] for job in jobs}) != len(jobs):
        raise ValueError("expected a separate seed and unique recordings")
    with (
        output.with_suffix(".shared.lock").open("a") as lock,
        tempfile.TemporaryDirectory(dir=output.parent) as tmp,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stage = Path(tmp) / "next.db"
        stage.touch(mode=0o600)
        shutil.copyfile(seed, stage)
        with closing(sqlite3.connect(stage, uri=True)) as db:
            ids = sorted(job["legacy"] for job in jobs if job["legacy"] is not None)
            if ids != [r[0] for r in db.execute("SELECT id FROM recordings ORDER BY id")]:
                raise ValueError("legacy recordings do not match the seed")
            db.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TEMP TABLE seed_text AS
                    SELECT event_key,text FROM calls JOIN documents ON calls.id=documents.call WHERE NOT calls.encrypted;
                DELETE FROM documents; DELETE FROM messages; DELETE FROM calls; DELETE FROM recordings;
                CREATE UNIQUE INDEX one_call ON calls(event_key);
                ALTER TABLE calls ADD COLUMN cleaned INTEGER DEFAULT 0;
            """)
            snapshots = {}
            for job in jobs:
                with overlay.sources(
                    root, job["ordinal"], job["layers"], legacy / "harvest.db", snapshots=snapshots
                ) as layers:
                    _append(db, root, None, layers)
            db.execute(
                "INSERT INTO documents SELECT id,text FROM calls JOIN seed_text USING(event_key) WHERE NOT encrypted"
            )
            _refresh_documents(db, transcripts)
            listen_conversations.rebuild(db)
            sources = (
                (
                    job["ordinal"],
                    [dict(layer, readers=sorted(layer["readers"])) for layer in job["layers"]],
                )
                for job in jobs
            )
            _mark_publication(db, sources, waiting=0)
            db.commit()
        os.replace(stage, output)


def publish(index, output, root, legacy, limit=20, seed=None, transcripts=None):
    """Publish complete recordings and optional read-only transcripts by call event key."""
    if output.is_symlink() or output.parent.stat().st_mode & 0o077 or limit < 1:
        raise ValueError("expected a private snapshot and positive batch size")
    if transcripts is not None and transcripts.resolve() == output.resolve():
        raise ValueError("choose a separate transcript source")
    root = root.resolve(strict=True)
    legacy = legacy.resolve(strict=True)
    if not legacy.is_relative_to(root):
        raise ValueError("legacy audio outside results")
    if output.resolve().is_relative_to(root):
        raise ValueError("keep the browser snapshot outside the sealed results")
    if seed:
        return _rebuild(index, seed, output, root, legacy, transcripts)
    jobs = _jobs(index)
    with (
        output.with_suffix(".shared.lock").open("a") as lock,
        tempfile.TemporaryDirectory(dir=output.parent) as tmp,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stage = Path(tmp) / "next.db"
        stage.touch(mode=0o600)
        shutil.copyfile(output, stage)
        with closing(sqlite3.connect(stage, uri=True)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='feed'").fetchone():
                raise ValueError("expected a browser snapshot")
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='accepted'").fetchone():
                _seed(db, jobs, legacy)
            for ordinal, *job in db.execute("SELECT * FROM accepted"):
                if tuple(job) != jobs.pop(ordinal, None):
                    raise ValueError("accepted recording changed, rebuild from seed")
            added = waiting = 0
            for ordinal, (plan, attempt, rid, digest) in jobs.items():
                if not rid:
                    if added == limit:
                        waiting += 1
                        continue
                    folder = root / plan / str(ordinal) / str(attempt)
                    if folder.resolve(strict=True) != folder:
                        raise ValueError("unexpected result link")
                    _append(db, folder, digest)
                    added += 1
                db.execute(
                    "INSERT INTO accepted VALUES(?,?,?,?,?)", (ordinal, plan, attempt, rid, digest)
                )
            cleared = db.execute(
                "UPDATE calls SET mp3=NULL,cleaned=0 WHERE encrypted AND mp3 IS NOT NULL"
            ).rowcount
            _refresh_documents(db, transcripts)
            if added or cleared:
                listen_conversations.rebuild(db)
            _mark_publication(db, db.execute("SELECT * FROM accepted ORDER BY ordinal"), waiting)
            db.commit()
        os.replace(stage, output)
    print(f"Added {added} recordings")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("index", "output", "root", "legacy"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument(
        "--seed", type=Path, help="Rebuild a release index from this frozen browser seed."
    )
    parser.add_argument(
        "--transcripts",
        type=Path,
        help="Separate SQLite transcript source matched by call event key.",
    )
    args = parser.parse_args()
    publish(**vars(args))
