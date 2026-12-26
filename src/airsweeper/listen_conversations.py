"""Rebuild private conversations from stored calls without running a radio reader."""

import argparse
import importlib
import json
import math
import os
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import chain
from pathlib import Path

from airsweeper import diagnostics, telemetry

VERSION = 3
_REPLICA_BATCH_ROWS = 500
# Starting estimates, in seconds. No receiver setting is implied.
GAPS = {
    "dmr": 3,
    "p25": 3,
    "p25p2": 3,
    "tetra": 3,
    "usb": 8,
    "lsb": 8,
    "airband-am": 6,
    "military-am": 5,
    "am": 5,
    "nfm": 5,
    "marine-fm": 8,
    "business-fm": 6,
    "repeater-fm": 5,
    "short-fm": 6,
    "amateur-fm": 5,
}


def _label(value):
    if value is None or str(value).strip().lower() in ("", "unknown"):
        return None
    return str(value).strip()


@dataclass
class Part:
    call: int
    key: str
    start: datetime
    end: datetime
    channel: int
    mode: str
    speaker: str | None
    radio: str | None
    quality: tuple
    route: tuple
    reason: str
    recording: int
    copy_of: int | None = None
    gap: float = 0


def _part(row):
    (
        call,
        key,
        start,
        hz,
        mode,
        slot,
        seconds,
        source,
        dest,
        mp3,
        fields,
        radio,
        encrypted,
        recording,
    ) = row
    f = json.loads(fields) if isinstance(fields, str) else fields
    if isinstance(start, str):
        start = datetime.fromisoformat(start)
    start = start.astimezone(UTC)
    end = start + timedelta(seconds=float(seconds or 0))
    src, dst = _label(source), _label(dest)
    system, reference = _label(f.get("system_id")), _label(f.get("call_id"))
    group = _label(f.get("talkgroup"))
    if f.get("group") is True:
        group = group or dst
    code = _label(f.get("code"))
    if f.get("colour") not in ("", None):
        code = f"CC {f['colour']}"
    # A DCS ring can start on different bits. Only equal sets of readings
    # identify the same ring. Partial intersections would bridge distinct codes.
    dcs = set()
    if code_value := _label(f.get("dcs_code")):
        dcs.add((code_value, f.get("inverted")))
        for reading in f.get("alternatives") or []:
            if isinstance(reading, dict) and reading.get("code"):
                dcs.add((str(reading["code"]), reading.get("inverted")))
    tone = (_label(f.get("ctcss_hz")), frozenset(dcs))
    # Missing evidence is never a wildcard. Even a network reference can be reused.
    conflict = group and (f.get("group") is False or (dst and dst != group))
    if conflict:
        # Inconsistent addressing is unsafe even when the reference matches.
        audience = ("unknown", key)
    elif group:
        audience = ("group", group)
    elif f.get("group") is False and src and dst:
        audience = ("private", *sorted((src, dst)))
    else:
        audience = ("unknown", dst, f.get("group"), src if not reference else None)
    if reference and system and not conflict:
        reason = "call identifier"
    elif audience[0] != "unknown":
        reason = audience[0]
    elif any(tone):
        reason = "channel and tone"
    elif slot is not None or code:
        reason = "channel and access"
    else:
        reason = "channel"
    scope = None if system and (reference or audience[0] != "unknown") else hz
    route = (mode, system, reference, scope, slot, code, tone, audience, encrypted)
    if end <= start or (f.get("group") is False and not (src and dst)):
        route += (key,)
    snr = f.get("snr_db")
    quality = (
        bool(mp3),
        float(snr) if snr not in (None, "") else -float("inf"),
        float(f.get("level_db") or -999),
        float(seconds or 0),
    )
    return Part(
        call,
        key,
        start,
        end,
        hz,
        mode,
        src,
        _label(radio) or _label(f.get("receiver")),
        quality,
        route,
        reason,
        recording,
    )


def _copy(first, part):
    return (
        first.radio
        and part.radio
        and first.radio != part.radio
        and first.channel == part.channel
        and first.speaker == part.speaker
        and part.start - first.start <= timedelta(milliseconds=100)
        and abs(part.end - first.end) <= timedelta(milliseconds=100)
        and min(first.end, part.end) - part.start >= (first.end - first.start) * 0.9
    )


def _groups(rows, limits, gaps):
    """Consume calls in UTC order. An ambiguous overlap breaks the chain."""
    active = {}
    for row in rows:
        p = _part(row)
        if p.route in active:
            members, last = active[p.route]
            gap = (p.start - max(other.end for other in last)).total_seconds()
            if gap < 0 and all(_copy(other, p) for other in last):
                last.append(p)
                best = max(last, key=lambda c: c.quality)
                for item in last:
                    item.copy_of = None if item is best else best.call
                members.append(p)
                continue
            # Measure before splitting. A recording boundary can hide activity.
            if gap > 0 and any(
                other.recording == p.recording and other.channel == p.channel for other in last
            ):
                bucket = min(121, math.ceil(gap * 2))
                gaps[p.mode, p.reason, bucket] += 1
            if 0 <= gap <= limits.get(p.mode, 4):
                p.gap = gap
                members.append(p)
                active[p.route] = members, [p]
                continue
            yield members
        active[p.route] = [p], [p]
    for members, _ in active.values():
        yield members


_SQLITE = """SELECT c.id,c.event_key,c.utc,c.frequency_hz,c.protocol,c.slot,c.seconds,
 c.source,c.destination,c.mp3,c.fields,r.radio,c.encrypted,c.recording FROM calls c
 JOIN recordings r ON r.id=c.recording WHERE coalesce(c.status,'')!='failed'
 ORDER BY c.utc,c.event_key"""
_POSTGRES = """SELECT e.id,e.event_key,e.t,e.freq_hz,p.name,c.slot,c.audio_seconds,
 e.fields->>'source',e.fields->>'destination',c.mp3,e.fields,r.radio,e.encrypted,e.recording_id
 FROM call c JOIN event e ON e.id=c.event_id JOIN recording r ON r.id=e.recording_id
 JOIN protocol p ON p.id=e.protocol_id WHERE c.status!='failed' ORDER BY e.t,e.event_key"""


def rebuild(db, *, replica=False, overrides=()):
    """Replace derived rows within the writer transaction after a completed run."""
    job = telemetry.start(parent=diagnostics.token(), kind="worker")
    began = time.monotonic()
    job.phase("write")
    try:
        with job.reader("conversations"):
            counts = _rebuild(db, replica, overrides)
    except BaseException as exc:
        job.finish(error=exc)
        raise
    groups = sum(v for k, v in counts.items() if k not in ("copies", "calls"))
    job.stage(
        "write", time.monotonic() - began, decoder="conversations", version=VERSION, results=groups
    )
    job.outcome("conversations", groups)
    job.rows(counts["calls"])
    job.finish()
    return counts


def _rebuild(db, replica, overrides):
    target = "call(event_id)" if replica else "calls(id)"
    stamp = "timestamptz" if replica else "TEXT"
    db.execute(f"""CREATE TABLE IF NOT EXISTS conversations(
      id TEXT PRIMARY KEY, version INTEGER NOT NULL, reason TEXT NOT NULL,
      uncertain INTEGER NOT NULL, start_utc {stamp}, end_utc {stamp})""")
    db.execute(f"""CREATE TABLE IF NOT EXISTS conversation_members(
      conversation TEXT REFERENCES conversations ON DELETE CASCADE,
      ordinal INTEGER NOT NULL, call BIGINT PRIMARY KEY REFERENCES {target} ON DELETE CASCADE,
      copy_of BIGINT REFERENCES {target} ON DELETE CASCADE, speaker TEXT, gap_seconds DOUBLE PRECISION,
      UNIQUE(conversation,ordinal))""")
    if replica:
        db.execute("""CREATE OR REPLACE VIEW conversation_parts AS
          SELECT g.id,g.version,g.start_utc,g.end_utc,g.reason,g.uncertain,m.ordinal,
            m.call,m.copy_of,m.speaker,m.gap_seconds,e.t,e.seconds,e.freq_hz,c.mp3
          FROM conversations g JOIN conversation_members m ON m.conversation=g.id
          JOIN event e ON e.id=m.call JOIN call c ON c.event_id=m.call""")
    else:
        db.execute(
            "CREATE INDEX IF NOT EXISTS conversation_member_copy ON conversation_members(copy_of)"
        )
    db.execute("DELETE FROM conversations")
    mark = "%s" if replica else "?"
    values = ",".join([mark] * 6)
    db.execute("""CREATE TABLE IF NOT EXISTS conversation_limits(
        mode TEXT PRIMARY KEY, seconds DOUBLE PRECISION NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS conversation_gaps(
        mode TEXT, reason TEXT, half_seconds INTEGER, total BIGINT, PRIMARY KEY(mode,reason,half_seconds))""")
    db.execute("DELETE FROM conversation_gaps")
    for option in overrides:
        mode, _, value = option.partition("=")
        seconds = float(value)
        if not mode or not 0 < seconds <= 60:
            raise ValueError("expected mode and pause in seconds")
        db.execute(
            f"""INSERT INTO conversation_limits VALUES ({mark},{mark})
            ON CONFLICT(mode) DO UPDATE SET seconds=excluded.seconds""",
            (mode, seconds),
        )
    limits = GAPS | dict(db.execute("SELECT mode,seconds FROM conversation_limits"))
    counts = Counter()
    gaps = Counter()
    parents, members = [], []
    with closing(db.cursor()) as cur:

        def flush():
            # Insert parents first for the foreign key. A long group can span batches.
            for table, rows in (("conversations", parents), ("conversation_members", members)):
                if rows:
                    placeholders = ",".join([f"({values})"] * len(rows))
                    cur.execute(
                        f"INSERT INTO {table} VALUES {placeholders}",
                        tuple(chain.from_iterable(rows)),
                    )
                    rows.clear()

        for group in _groups(db.execute(_POSTGRES if replica else _SQLITE), limits, gaps):
            first = group[0]
            end = max(p.end for p in group)
            parent = (
                first.key,
                VERSION,
                first.reason,
                int(first.reason != "call identifier"),
                first.start.isoformat(),
                end.isoformat(),
            )
            parts = (
                (first.key, i, p.call, p.copy_of, p.speaker, p.gap) for i, p in enumerate(group)
            )
            if replica:
                parents.append(parent)
                for part in parts:
                    members.append(part)
                    if len(members) == _REPLICA_BATCH_ROWS:
                        flush()
            else:
                cur.execute(f"INSERT INTO conversations VALUES ({values})", parent)
                cur.executemany(f"INSERT INTO conversation_members VALUES ({values})", list(parts))
            counts[first.reason] += 1
            counts["copies"] += sum(p.copy_of is not None for p in group)
            counts["calls"] += len(group)
        if replica:
            flush()
        cur.executemany(
            f"INSERT INTO conversation_gaps VALUES ({','.join([mark] * 4)})",
            [(*key, n) for key, n in gaps.items()],
        )
    return counts


def _search(db, words):
    text = "NULL"
    join = where = ""
    speaker = "m.speaker"
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='transcript_speakers'").fetchone():
        join = "LEFT JOIN transcript_speakers s ON s.conversation=g.id AND s.call=m.call"
        speaker = "coalesce(s.label,m.speaker)"
    if words is not None:
        text = "t.text"
        docs = (
            "automatic_document"
            if db.execute("SELECT 1 FROM sqlite_schema WHERE name='automatic_document'").fetchone()
            else "transcript_document"
        )
        join += f" LEFT JOIN {docs} t ON t.call=c.id"
        where = f"""WHERE g.id IN (SELECT x.conversation FROM conversation_members x
          JOIN {docs} d ON d.call=x.call WHERE instr(lower(d.text),lower(?))>0)"""
    return db.execute(
        f"""SELECT g.id,g.version,g.start_utc,g.end_utc,g.reason,g.uncertain,m.ordinal,
      m.call,{speaker} AS speaker,m.copy_of,m.gap_seconds,c.utc,c.seconds,c.frequency_hz,c.protocol,{text} AS text
      FROM conversations g JOIN conversation_members m ON m.conversation=g.id
      JOIN calls c ON c.id=m.call {join} {where}
      ORDER BY g.start_utc,g.id,m.ordinal""",
        () if words is None else (words,),
    )


def _render(db, key, output):
    rows = db.execute(
        """SELECT c.mp3,c.utc,c.seconds FROM conversation_members m
        JOIN calls c ON c.id=m.call WHERE m.conversation=? AND m.copy_of IS NULL
        AND c.mp3 IS NOT NULL AND c.encrypted=0 ORDER BY m.ordinal""",
        (key,),
    )
    render_parts(rows, output)


def render_parts(rows, output):
    """Join ordered (local file, UTC, duration) rows and shorten long pauses."""
    end = None
    ffmpeg = ["ffmpeg", "-nostdin", "-loglevel", "error", "-xerror", "-threads", "1"]
    pcm = ["-ar", "16000", "-ac", "1", "-f", "s16le"]
    with tempfile.TemporaryFile() as audio:
        for file, utc, seconds in rows:
            start = datetime.fromisoformat(utc)
            if end is not None:
                gap = min(1, max(0, (start - end).total_seconds()))
                audio.write(bytes(2 * round(16000 * gap)))
                audio.flush()
            diagnostics.run_program(
                [*ffmpeg, "-f", "mp3", "-i", file, *pcm, "pipe:1"],
                stdout=audio,
                stderr=subprocess.PIPE,
                check=True,
                timeout=180,
            )
            end = start + timedelta(seconds=seconds or 0)
        if not audio.tell():
            raise ValueError("no playable parts")
        audio.seek(0)
        with tempfile.NamedTemporaryFile(dir=output.parent) as encoded:
            diagnostics.run_program(
                [*ffmpeg, *pcm, "-i", "pipe:0", "-c:a", "libmp3lame", "-f", "mp3", "pipe:1"],
                stdin=audio,
                stdout=encoded,
                stderr=subprocess.PIPE,
                check=True,
                timeout=300,
            )
            os.link(encoded.name, output)


def command(argv):
    """Rebuild either store or query and render an existing local conversation."""
    parser = argparse.ArgumentParser(prog="airsweeper listen conversations")
    store = parser.add_mutually_exclusive_group(required=True)
    store.add_argument("--database", type=Path)
    store.add_argument("--dsn-file", type=Path, help="rebuild on the search copy after sync")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--gap",
        action="append",
        metavar="MODE=SECONDS",
        help="save a pause limit and regroup this store (repeatable)",
    )
    action.add_argument("--gaps", action="store_true", help="show measured pause counts")
    action.add_argument("--list", action="store_true", help="list all members in order")
    action.add_argument("--words", help="find a phrase in local transcripts")
    action.add_argument("--play", metavar="ID", help="render one conversation")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    query = args.list or args.words is not None or args.play is not None
    if query != bool(args.output) or (query and args.dsn_file):
        parser.error("search and playback require a local database and output path")
    try:
        with diagnostics.command("conversations"):
            return _run(args, query)
    except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error) as error:
        parser.error(f"conversation operation failed ({type(error).__name__})")


def _histogram(db):
    limits = GAPS | dict(db.execute("SELECT mode,seconds FROM conversation_limits"))
    for mode, reason, bucket, total in db.execute(
        "SELECT * FROM conversation_gaps ORDER BY mode,reason,half_seconds"
    ):
        print(
            json.dumps(
                {
                    "mode": mode,
                    "reason": reason,
                    "through_s": bucket / 2 if bucket <= 120 else None,
                    "count": total,
                    "limit_s": limits.get(mode, 4),
                }
            )
        )
    return 0


def _run(args, query):
    from airsweeper import listen_search, listen_store

    if args.dsn_file:
        pg = importlib.import_module("psycopg")
        try:
            with pg.connect(listen_search.private(args.dsn_file), connect_timeout=12) as db:
                db.execute("SET LOCAL search_path=radio,public")
                db.execute("SELECT pg_advisory_xact_lock(119323301)")
                if args.gaps:
                    return _histogram(db)
                counts = rebuild(db, replica=True, overrides=args.gap or ())
        except pg.Error as error:
            raise ValueError("search copy unavailable") from error
    else:
        if not args.database.is_file():
            raise ValueError("listen database missing")
        query = query or args.gaps
        with closing(listen_store._open(args.database, read_only=query)) as db, db:
            db.execute("BEGIN" if query else "BEGIN IMMEDIATE")
            if args.gaps:
                return _histogram(db)
            if args.play is not None:
                _render(db, args.play, args.output)
                return 0
            if args.list or args.words is not None:
                rows = _search(db, args.words)
                with os.fdopen(
                    os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
                ) as stream:
                    for row in rows:
                        print(json.dumps(dict(row)), file=stream)
                return 0
            counts = rebuild(db, overrides=args.gap or ())
    print(json.dumps(counts, sort_keys=True))
    return 0
