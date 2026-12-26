"""Private offline listen results. No import from the survey, detectors or web server."""

import argparse
import csv
import fcntl
import hashlib
import json
import os
import sqlite3
import stat
import sys
from collections.abc import Generator, Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TextIO

from airsweeper.listen_metadata import normalise


def _stamp(value: str) -> str:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("time needs a UTC offset")
    return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _key(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, allow_nan=False).encode()).hexdigest()


def page_identity(fields: dict) -> str:
    """Exclude signal measurements, timing estimates and session-specific duplicate flags."""
    return _key(
        *(
            fields.get(k)
            for k in (
                "speed",
                "levels",
                "routing",
                "address",
                "function",
                "service",
                "type",
                "text",
            )
        )
    )


def _open(
    path: Path, *, read_only: bool = False, allow_feed: bool = False, immutable: bool = False
) -> sqlite3.Connection:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for p in [path.parent, path, Path(str(path) + "-shm"), Path(str(path) + "-wal")]:
        try:
            info = p.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("listen needs a private database and folder")
    if read_only:
        return _connect(path, read_only=True, allow_feed=allow_feed, immutable=immutable)
    # Serialise the first WAL change too. SQLite cannot change journal
    # mode inside a transaction, and simultaneous first opens can race it.
    # POSIX closes release every record lock this process owns on that inode.
    # Never close a second handle to a database that SQLite already has open.
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    sidecar = path.with_name("." + path.name + ".open")
    with os.fdopen(os.open(sidecar, flags, 0o600), "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not path.exists():
            os.close(os.open(path, flags | os.O_EXCL, 0o600))
        return _connect(path, read_only=False)


def _connect(
    path: Path, *, read_only: bool, allow_feed: bool = False, immutable: bool = False
) -> sqlite3.Connection:
    db = sqlite3.connect(
        path.absolute().as_uri()
        + ("?immutable=1" if immutable else "?mode=ro" if read_only else "?mode=rw"),
        uri=True,
        timeout=20,
    )
    try:
        db.row_factory = sqlite3.Row
        db.execute("pragma foreign_keys=on")
        v = db.execute("pragma user_version").fetchone()[0]
        if (
            read_only
            and allow_feed
            and v == 1
            and db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='feed'"
            ).fetchone()
        ):
            return db
        if v == 0 and not read_only:
            if db.execute("select 1 from sqlite_schema where type='table'").fetchone():
                raise ValueError("not a listen database")
            db.execute("pragma journal_mode=wal")
            db.executescript(Path(__file__).with_name("listen_store.sql").read_text())
        elif (
            v not in (1, 2)
            or not db.execute("select 1 from sqlite_schema where name='latest_messages'").fetchone()
        ):
            raise ValueError("unsupported listen database")
        if not read_only:
            db.execute("""CREATE TABLE IF NOT EXISTS recording_identity(
               uid TEXT PRIMARY KEY, recording INTEGER UNIQUE REFERENCES recordings ON DELETE CASCADE, location TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS position_call ON positions(call)")
            db.execute(
                "CREATE INDEX IF NOT EXISTS message_link ON messages(recording, frequency_hz, utc)"
            )

        if not read_only and v < 2:
            db.executescript(Path(__file__).with_name("listen_observations.sql").read_text())
        if (
            not read_only
            and not db.execute(
                "select 1 from sqlite_schema where type='view' and name='position_matches'"
            ).fetchone()
        ):
            _install_links(db)
        return db
    except BaseException:
        db.close()
        raise


def _install_links(db: sqlite3.Connection) -> None:
    """An event can arrive before, after or between matching voice calls."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE VIEW position_matches AS
            SELECT m.id AS message,(SELECT CASE WHEN count(*)=1 THEN min(c.id) END
              FROM calls c WHERE c.recording=m.recording AND c.frequency_hz=m.frequency_hz
              AND c.encrypted=0 AND c.mp3 IS NOT NULL AND c.utc<=m.utc
              AND julianday(c.utc)+c.seconds/86400.0>=julianday(m.utc)) AS matched
            FROM messages m""")
        update = "UPDATE positions SET call=(SELECT matched FROM position_matches WHERE message=positions.message)"
        db.execute(update)
        for operation, aliases in (
            ("INSERT", ("new",)),
            ("UPDATE", ("old", "new")),
            ("DELETE", ("old",)),
        ):
            scope = " OR ".join(
                f"(recording={alias}.recording AND frequency_hz={alias}.frequency_hz AND {alias}.mp3 IS NOT NULL AND utc>={alias}.utc AND julianday(utc)<=julianday({alias}.utc)+{alias}.seconds/86400.0)"
                for alias in aliases
            )
            db.execute(f"""CREATE TRIGGER relink_{operation} AFTER {operation} ON calls BEGIN
                 {update} WHERE message IN (SELECT id FROM messages WHERE {scope});
                 END""")


@contextmanager
def run(
    path: Path, settings: dict, program: str = "listen"
) -> Generator[tuple[sqlite3.Connection, int]]:
    with closing(_open(path)) as db:
        with db:
            version = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            ident = db.execute(
                "INSERT INTO runs(program,version,settings) VALUES(?,?,?) RETURNING id",
                (program, version, json.dumps(settings)),
            ).fetchone()[0]
        result = "failed"
        try:
            yield db, ident
            if program in ("listen", "import", "harvest"):
                from airsweeper.listen_conversations import rebuild

                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                rebuild(db)
            result = "ok"
        finally:
            if result == "failed":
                db.rollback()
            with db:
                updated = db.execute(
                    "UPDATE runs SET result=?,ended=CURRENT_TIMESTAMP WHERE id=? AND result='running'",
                    (result, ident),
                )
                if updated.rowcount != 1:
                    raise sqlite3.IntegrityError("missing run during finalisation")


def identity(r: dict) -> str:
    """A whole capture identity. A truncated cut does not change it."""
    if r.get("uid"):
        return str(r["uid"])
    samples = r.get("samples")
    if samples is None and r.get("seconds") is not None and r.get("fs"):
        samples = round(float(r["seconds"]) * int(r["fs"]))
    checksum = r.get("checksum") or r.get("sha512") or r.get("sha256")
    if r.get("start") and r.get("hz") and r.get("fs") and (samples is not None or checksum):
        return _key(
            "capture",
            int(r["hz"]),
            int(r["fs"]),
            _stamp(r["start"]),
            samples,
            checksum or "",
            (r.get("radio"), str(Path(r["path"]).absolute())) if not checksum else None,
        )
    if checksum:
        return _key("checksum", checksum)
    return _key("unidentified", str(Path(r["path"]).absolute()))


def _source(r: dict, row: dict, folder: Path) -> dict:
    if r.get("path"):
        return r
    # Loose reports may predate capture identity. Do not merge unrelated
    # recordings just because two independent exports used the same basename.
    name = row.get("recording") or "."
    return {
        "path": str((folder / name).absolute()),
        "uid": row.get("recording_uid"),
        "radio": row.get("receiver"),
        "hz": row.get("centre_hz"),
        "fs": row.get("sample_rate"),
        "start": row.get("recording_start"),
        "samples": row.get("recording_samples"),
        "seconds": row.get("recording_seconds"),
        "checksum": row.get("recording_checksum"),
    }


def _recording(db: sqlite3.Connection, r: dict) -> int:
    uid = identity(r)
    path = str(r["path"])
    old = db.execute("SELECT recording FROM recording_identity WHERE uid=?", (uid,)).fetchone()
    if old:
        db.execute(
            "UPDATE recording_identity SET location=? WHERE uid=? AND location<>?",
            (path, uid, path),
        )
        return old[0]
    other = db.execute(
        "SELECT 1 FROM recordings JOIN recording_identity ON recordings.id=recording WHERE recordings.path=?",
        (path,),
    ).fetchone()
    if other:
        path = path + "#" + uid
    rec = db.execute(
        """INSERT INTO recordings(path,radio,centre_hz,rate,start,seconds) VALUES(?,?,?,?,?,?)
       ON CONFLICT(path) DO UPDATE SET path=excluded.path RETURNING id""",
        (path, r.get("radio"), r.get("hz"), r.get("fs"), r.get("start"), r.get("seconds")),
    ).fetchone()[0]
    db.execute("INSERT INTO recording_identity VALUES(?,?,?)", (uid, rec, str(r["path"])))
    return rec


def replace(
    db: sqlite3.Connection,
    run_id: int,
    folder: Path,
    rows: Iterable[tuple[str, dict]],
    recording: dict,
    *,
    frequency_hz: int,
    decoder: str,
    generation: int,
    first: int = 0,
    stop: int = 2**63 - 1,
) -> int:
    """Replace a completed pass within the caller's transaction. Never drop observations."""
    if not 0 <= first < stop <= 2**63 - 1 or generation < 0 or not decoder:
        raise ValueError("invalid replacement interval")
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    db.execute("SAVEPOINT decoder_write")
    try:
        rec = _recording(db, recording)
        resolved = (identity(recording), rec) if recording.get("path") else None
        scope = (rec, frequency_hz, decoder)
        if db.execute(
            """SELECT 1 FROM decoder_passes WHERE recording=? AND frequency_hz=? AND decoder=?
              AND first<? AND stop>? AND generation>? LIMIT 1""",
            (*scope, stop, first, generation),
        ).fetchone():
            raise ValueError("older decoder generation")
        bounds = (*scope, first, stop)
        where = (
            "recording=? AND frequency_hz=? AND decoder=? AND sample_offset>=? AND sample_offset<?"
        )
        # Leave matching audio rows in place for _item's longest-call UPSERT.
        # A new privacy verdict must still be able to withdraw the old audio.
        rows = list(rows)
        keep = [
            _key(
                identity(recording),
                row["sample_offset"],
                frequency_hz,
                row["mode"],
                str(row.get("slot") or ""),
                row.get("event_index", 0),
            )
            for kind, row in rows
            if kind == "calls"
            and row.get("file")
            and row.get("mode")
            and not row.get("encrypted")
            and not row.get("metadata_only")
        ]
        db.execute(f"DELETE FROM messages WHERE {where}", bounds)
        if keep:
            where += " AND event_key NOT IN (SELECT value FROM json_each(?))"
            bounds = (*bounds, json.dumps(keep))
        db.execute(
            f"UPDATE positions SET call=NULL WHERE call IN (SELECT id FROM calls WHERE {where})",
            bounds,
        )
        db.execute(f"DELETE FROM calls WHERE {where}", bounds)
        count = 0
        for kind, row in rows:
            if not first <= row["sample_offset"] < stop or row["frequency_hz"] != frequency_hz:
                raise ValueError("row outside replacement interval")
            if row.get("status") == "failed":
                raise ValueError("failed pass cannot replace content")
            _item(
                db, run_id, recording, {**row, "decoder": decoder}, kind, folder, resolved=resolved
            )
            count += 1
        db.execute(
            "INSERT OR REPLACE INTO decoder_passes VALUES(?,?,?,?,?,?)",
            (*scope, first, stop, generation),
        )
    except BaseException:
        db.execute("ROLLBACK TO decoder_write")
        raise
    finally:
        db.execute("RELEASE decoder_write")
    return count


def _observation(db: sqlite3.Connection, identity: tuple, row: dict) -> str:
    path, run, rec, utc, hz, protocol, fields = identity
    offset = row["sample_offset"]
    key = _key(path, offset, hz, protocol, row.get("event_index", 0))
    db.execute(
        """INSERT INTO observations(event_key,run,recording,sample_offset,utc,frequency_hz,protocol,
      width_hz,duration_s,level_db,modulation,symbol_rate,deviation_hz,sync,layout,group_id,fields)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
      ON CONFLICT(event_key) DO UPDATE SET run=excluded.run,fields=json_patch(fields,excluded.fields),
      width_hz=coalesce(excluded.width_hz,width_hz),duration_s=coalesce(excluded.duration_s,duration_s),
      level_db=coalesce(excluded.level_db,level_db),modulation=coalesce(excluded.modulation,modulation),
      symbol_rate=coalesce(excluded.symbol_rate,symbol_rate),deviation_hz=coalesce(excluded.deviation_hz,deviation_hz),
      sync=coalesce(excluded.sync,sync),layout=coalesce(excluded.layout,layout),group_id=coalesce(excluded.group_id,group_id)""",
        (
            key,
            run,
            rec,
            offset,
            utc,
            hz,
            protocol,
            *(
                row.get(name)
                for name in (
                    "width_hz",
                    "duration_s",
                    "level_db",
                    "modulation",
                    "symbol_rate",
                    "deviation_hz",
                    "sync",
                    "layout",
                    "group_id",
                )
            ),
            fields,
        ),
    )

    return key


def call_index(source, destination) -> int:
    """A protected pair may share its onset and slot with other pairs."""
    return 1 + int(_key("pair", str(source or ""), str(destination or ""))[:15], 16)


def _item(
    db: sqlite3.Connection,
    run_id: int,
    r: dict,
    row: dict,
    kind: str,
    folder: Path,
    *,
    resolved: tuple[str, int] | None = None,
) -> str | None:
    r = _source(r, row, folder)
    uid, rec = resolved or (identity(r), _recording(db, r))
    utc = _stamp(row.get("utc") or row.get("start_utc") or r["start"])
    hz = int(row.get("frequency_hz") or row.get("control_hz") or round(float(row["mhz"]) * 1e6))
    protocol = row.get("mode") or row.get("format") or row.get("system") or "control"
    encrypted = int(str(row.get("encrypted", "")).lower() not in ("", "none", "0", "false"))
    if kind == "calls" and encrypted and "event_index" not in row:
        row = {**row, "event_index": call_index(row.get("source"), row.get("destination"))}
    typed = normalise(row, protocol, kind)
    fields = json.dumps(typed, ensure_ascii=False, allow_nan=False, sort_keys=True)
    if "sample_offset" in row and (
        type(row["sample_offset"]) is not int or row["sample_offset"] < 0
    ):
        raise ValueError("expected absolute sample offset")
    if kind == "observations":
        return _observation(db, (uid, run_id, rec, utc, hz, protocol, fields), typed)
    if kind == "calls":
        name = row.get("file")
        audio = (
            str(folder.absolute() / name)
            if name and name.endswith(".mp3") and Path(name).name == name
            else None
        )
        # A failed stretch can resolve to several slots with later first
        # voice samples. Its transmission onset is shared by all of them.
        onset = _stamp(row.get("onset_utc") or utc)
        if row.get("status") == "failed":
            if db.execute(
                """SELECT 1 FROM calls WHERE recording=? AND frequency_hz=? AND protocol=?
                AND coalesce(json_extract(fields,'$.onset_utc'),utc)=? AND status IS NOT 'failed'""",
                (rec, hz, protocol, onset),
            ).fetchone():
                return
        else:
            db.execute(
                "DELETE FROM calls WHERE recording=? AND frequency_hz=? AND protocol=? AND utc=? AND status='failed'",
                (rec, hz, protocol, onset),
            )
        key = _key(
            uid,
            row.get("sample_offset", utc),
            hz,
            protocol,
            str(row.get("slot") or ""),
            row.get("event_index", 0),
        )
        if "sample_offset" not in row and (
            "event_index" not in row
            or (
                encrypted
                and row["event_index"] == call_index(row.get("source"), row.get("destination"))
            )
        ):
            # Accept checkpoints and imports written with the old filename-based key.
            old = db.execute(
                """SELECT event_key FROM calls WHERE recording=? AND frequency_hz=?
                AND protocol=? AND utc=? AND coalesce(slot,0)=? AND json_extract(fields,'$.event_index') IS NULL
                AND encrypted=? AND (?=0 OR (coalesce(source,'')=? AND coalesce(destination,'')=?)) LIMIT 1""",
                (
                    rec,
                    hz,
                    protocol,
                    utc,
                    int(row.get("slot") or 0),
                    encrypted,
                    encrypted,
                    str(row.get("source") or ""),
                    str(row.get("destination") or ""),
                ),
            ).fetchone()
            if old and old[0] != key:
                db.execute("UPDATE calls SET event_key=? WHERE event_key=?", (key, old[0]))
        db.execute(
            """INSERT INTO calls(event_key,run,recording,utc,frequency_hz,protocol,status,slot,seconds,source,destination,encrypted,mp3,fields)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_key) DO UPDATE SET fields=excluded.fields,mp3=excluded.mp3,run=excluded.run,
        status=excluded.status,seconds=excluded.seconds,source=excluded.source,destination=excluded.destination,encrypted=excluded.encrypted
        WHERE (calls.mp3 IS NULL AND (excluded.mp3 IS NOT NULL OR coalesce(excluded.seconds,0)>=coalesce(calls.seconds,0)))
        OR (excluded.mp3 IS NOT NULL AND coalesce(excluded.seconds,0)>=coalesce(calls.seconds,0))""",
            (
                key,
                run_id,
                rec,
                utc,
                hz,
                protocol,
                row.get("status"),
                row.get("slot") or None,
                row.get("seconds") or None,
                row.get("source"),
                row.get("destination"),
                encrypted,
                audio,
                fields,
            ),
        )
        return key
    data = row.get("decoded", row)
    if not isinstance(data, dict):
        raise TypeError("expected decoded fields")
    check = row.get("check")
    ok = row.get("passed")
    if encrypted or (kind == "positions" and (ok is not True or not check)):
        raise ValueError("expected clear data and checked positions")
    raw = data.get("frame_hex")
    if raw and (ok is not True or not check):
        raise ValueError("unchecked frame")
    body = bytes.fromhex(raw) if raw else None
    if "sample_offset" in row:
        key = _key(
            uid,
            row["sample_offset"],
            hz,
            protocol,
            kind,
            row.get("event_index", 0),
            body.hex() if body else "",
        )
    else:
        key = _key(
            uid,
            utc,
            hz,
            protocol,
            kind,
            {k: v for k, v in row.items() if k not in ("recording", "file")},
        )
    # The packet slicer merges phases within 4 ms. A different FFT length can
    # move the first valid phase by a symbol. Keep the original key and sample
    # together if the same checked frame is already there.
    if (
        kind == "messages"
        and ok
        and "sample_offset" in row
        and (
            (body and protocol in ("ax25", "il2p", "fx25"))
            or (protocol in ("pocsag", "flex") and "event_index" in row)
        )
    ):
        stamp = datetime.fromisoformat(utc)
        delta = timedelta(milliseconds=4)
        existing = db.execute(
            """SELECT event_key FROM messages WHERE recording=? AND protocol=? AND frequency_hz=?
            AND utc>? AND utc<? AND passed=1 AND raw IS ? AND event_key<>?
            AND coalesce(json_extract(fields,'$.event_index'),0)=? LIMIT 1""",
            (
                rec,
                protocol,
                hz,
                _stamp((stamp - delta).isoformat()),
                _stamp((stamp + delta).isoformat()),
                body,
                key,
                row.get("event_index", 0),
            ),
        ).fetchone()
        if existing:
            return existing[0]
    saved = db.execute(
        """INSERT INTO messages(event_key,run,recording,utc,frequency_hz,protocol,variant,frame_type,check_kind,passed,snr,encrypted,text,fields,raw,decoder,version)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,coalesce(?,(SELECT version FROM runs WHERE id=?)))
    ON CONFLICT(event_key) DO UPDATE SET run=excluded.run, fields=json_patch(fields,excluded.fields),
        text=coalesce(excluded.text,text),variant=coalesce(excluded.variant,variant), snr=coalesce(excluded.snr,snr),
        decoder=excluded.decoder, version=excluded.version, passed=coalesce(excluded.passed,passed), check_kind=coalesce(excluded.check_kind,check_kind)
        WHERE messages.passed IS NOT 1 OR excluded.passed=1 RETURNING id""",
        (
            key,
            run_id,
            rec,
            utc,
            hz,
            protocol,
            data.get("variant"),
            data.get("type", kind),
            check,
            ok,
            typed.get("snr_db"),
            encrypted,
            data.get("text"),
            fields,
            body,
            typed.get("decoder", protocol),
            typed.get("decoder_version"),
            run_id,
        ),
    ).fetchone()
    if not saved:
        return
    mid = saved[0]
    if kind == "positions":
        call = db.execute(
            "SELECT matched FROM position_matches WHERE message=?", (mid,)
        ).fetchone()[0]
        db.execute(
            """INSERT INTO positions(message,call,latitude,longitude,altitude,speed,course,format) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(message) DO UPDATE SET call=excluded.call,latitude=excluded.latitude,longitude=excluded.longitude,altitude=excluded.altitude,speed=excluded.speed,course=excluded.course""",
            (
                mid,
                call,
                row["latitude"],
                row["longitude"],
                data.get("altitude"),
                data.get("speed"),
                data.get("course"),
                protocol,
            ),
        )

    return key


def insert(
    db: sqlite3.Connection,
    run_id: int,
    folder: Path,
    rows: Iterable[tuple[str, dict]],
    recording: dict,
) -> int:
    """Join the caller's transaction so progress and decoded rows commit together."""
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    total = 0
    for kind, row in rows:
        _item(db, run_id, recording, row, kind, folder)
        total += 1
    return total


def write(
    db: sqlite3.Connection,
    run_id: int,
    folder: Path,
    rows: Iterable[tuple[str, dict]],
    recording: dict | None = None,
) -> int:
    """Commit small batches and link only unambiguous same-recording fixes."""
    from itertools import batched

    total = 0
    for batch in batched(rows, 256, strict=False):
        with db:
            total += insert(db, run_id, folder, batch, recording or {})
    return total


def reports(folder: Path, *, data: bool) -> Iterator[tuple[str, dict]]:
    for name in ("calls", "messages", "positions", "channels"):
        if name != "calls" and not data:
            continue
        p = folder / (name + ".jsonl")
        if p.is_file():
            with p.open() as stream:
                for line in stream:
                    yield name, json.loads(line)
        elif name == "calls" and (folder / "calls.csv").is_file():
            with (folder / "calls.csv").open(newline="") as stream:
                for row in csv.DictReader(stream):
                    yield name, row


def _query(db: sqlite3.Connection, args: argparse.Namespace, stream: TextIO) -> None:
    query = "SELECT m.utc,m.frequency_hz,m.protocol,m.fields,m.text,p.latitude,p.longitude FROM messages m LEFT JOIN positions p ON p.message=m.id"
    if args.kind == "observations":
        query = "SELECT utc,frequency_hz,protocol,fields,NULL AS text,NULL AS latitude,NULL AS longitude FROM observations"
    if args.kind == "calls":
        query = "SELECT utc,frequency_hz,protocol,fields,NULL AS text,NULL AS latitude,NULL AS longitude FROM calls"
    conditions = []
    values = []
    if args.kind == "positions" or args.format == "geojson":
        conditions.append("latitude IS NOT NULL")
    if args.protocol:
        conditions.append("protocol=?")
        values.append(args.protocol)
    if args.mhz:
        conditions.append("frequency_hz=?")
        values.append(round(args.mhz * 1e6))
    if args.after:
        conditions.append("utc>=?")
        values.append(_stamp(args.after))
    if args.before:
        conditions.append("utc<?")
        values.append(_stamp(args.before))
    if args.words:
        if args.kind in ("calls", "observations"):
            raise ValueError("word search needs messages")
        conditions.append("m.id IN (SELECT rowid FROM search WHERE search MATCH ?)")
        values.append('"' + args.words.replace('"', '""') + '"')
    if args.text:
        conditions.append("instr(lower(text),lower(?))>0")
        values.append(args.text)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    cursor = db.execute(query + " ORDER BY utc DESC LIMIT ?", (*values, args.limit))
    writer = csv.writer(stream)
    if args.format == "csv":
        writer.writerow(col[0] for col in cursor.description)
    if args.format == "geojson":
        stream.write('{"type":"FeatureCollection","features":[')
    for i, row in enumerate(cursor):
        if args.format == "csv":
            writer.writerow(
                "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
                for v in row
            )
        elif args.format == "geojson":
            if i:
                stream.write(",")
            json.dump(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [row["longitude"], row["latitude"]],
                    },
                    "properties": json.loads(row["fields"]),
                },
                stream,
            )
        else:
            print(row["fields"], file=stream)
    if args.format == "geojson":
        stream.write("]}\n")


def command(argv: list[str], default: Path = Path("calls/listen.db")) -> int:
    parser = argparse.ArgumentParser(prog="airsweeper listen " + argv[0])
    parser.add_argument("--database", type=Path, default=default)
    if argv[0] == "import":
        parser.add_argument("folders", type=Path, nargs="+")
        parser.add_argument(
            "--save-data", action="store_true", help="include checked positions and messages"
        )
    else:
        parser.add_argument(
            "--kind", choices=("messages", "positions", "calls", "observations"), default="messages"
        )
        parser.add_argument("--format", choices=("csv", "jsonl", "geojson"), default="jsonl")
        parser.add_argument("--output", type=Path)
        parser.add_argument("--protocol")
        parser.add_argument("--mhz", type=float)
        parser.add_argument("--text")
        parser.add_argument("--words", help="search for an indexed phrase")
        parser.add_argument("--from", dest="after")
        parser.add_argument("--to", dest="before")
        parser.add_argument("--limit", type=int, default=-1)
    args = parser.parse_args(argv[1:])
    try:
        if argv[0] == "import":
            from airsweeper import diagnostics

            with (
                diagnostics.command("import") as active,
                diagnostics.phase("write"),
                run(args.database, {"data": args.save_data}, "import") as (db, ident),
            ):
                count = sum(
                    write(db, ident, p, reports(p, data=args.save_data)) for p in args.folders
                )
                if active:
                    active.job.rows(count)
                print(count, "rows read")
        else:
            with closing(_open(args.database, read_only=True)) as db:
                if args.output:
                    with os.fdopen(
                        os.open(args.output, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600),
                        "w",
                        newline="",
                    ) as stream:
                        _query(db, args, stream)
                else:
                    _query(db, args, sys.stdout)
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, OverflowError) as exc:
        print("listen", argv[0], "failed", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


POSITION_CHECKS = {
    "rs41": "block CRC",
    "dfm": "Hamming",
    "m10": "Meteomodem checksum",
    "m20": "Meteomodem checksum",
    "beacon-406": "BCH-1 and BCH-2",
    "beacon-406-sgb": "BCH(250,202)",
    "aprs": "AX.25 FCS",
    "dmr-lrrp": "DMR CRC32",
    "ysf": "YSF GPS sum",
    "m17": "LSF CRC16",
    "dstar-dprs": "DPRS CRC16",
    "dstar-nmea": "NMEA XOR",
    "dmr-gps": "embedded link control sum",
    "dmr-udt": "UDT CRC-16",
    "dmr-lip": "USBD CRC-16",
}


def _begin_window(db: sqlite3.Connection, key: str) -> None:
    """Release only rows owned exclusively by a superseded listen checkpoint."""
    db.execute("""CREATE TABLE IF NOT EXISTS listen_rows(
      checkpoint TEXT,kind TEXT,event_key TEXT,PRIMARY KEY(checkpoint,kind,event_key))""")
    db.execute("CREATE INDEX IF NOT EXISTS listen_owners ON listen_rows(kind,event_key)")
    prefix = key.rsplit(":", 1)[0] + ":"
    for (old,) in db.execute(
        "SELECT key FROM progress WHERE key GLOB ? AND key<>?", (prefix + "*", key)
    ).fetchall():
        for table in ("messages", "calls", "observations"):
            keys = """SELECT r.event_key FROM listen_rows r WHERE r.checkpoint=? AND r.kind=?
              AND NOT EXISTS (SELECT 1 FROM listen_rows o WHERE o.kind=r.kind
                 AND o.event_key=r.event_key AND o.checkpoint<>r.checkpoint)"""
            if table == "calls":
                db.execute(
                    f"UPDATE positions SET call=NULL WHERE call IN (SELECT id FROM calls WHERE event_key IN ({keys}))",
                    (old, table),
                )
            db.execute(f"DELETE FROM {table} WHERE event_key IN ({keys})", (old, table))
        db.execute("DELETE FROM listen_rows WHERE checkpoint=?", (old,))
        db.execute("DELETE FROM progress WHERE key=?", (old,))


def save_batch(
    store: tuple[sqlite3.Connection, int],
    folder: Path,
    recording: dict,
    key: str,
    batch: dict,
    *,
    clear_fault: str | None = None,
) -> None:
    """Only called with positions from the checked radio readers."""
    db, ident = store
    rows = [("calls", v) for v in batch["calls"]]
    rows.extend(
        ("positions", {**v, "passed": True, "check": POSITION_CHECKS[v["format"]]})
        for v in batch["positions"]
    )
    rows.extend(("messages", v) for v in batch["messages"])
    rows.extend(("observations", v) for v in batch.get("observations", []))
    with db:
        if key.startswith("window:"):
            db.execute("BEGIN IMMEDIATE")
            _begin_window(db, key)
            for kind, row in rows:
                event = _item(db, ident, recording, row, kind, folder)
                if event:
                    table = "messages" if kind == "positions" else kind
                    db.execute(
                        "INSERT OR IGNORE INTO listen_rows VALUES (?,?,?)", (key, table, event)
                    )
        else:
            insert(db, ident, folder, rows, recording)
        if clear_fault is not None:
            db.execute("DELETE FROM progress WHERE key=?", (clear_fault,))
        db.execute(
            "INSERT OR REPLACE INTO progress VALUES (?,?)",
            (key, json.dumps({**batch, "messages": [], "observations": []}, allow_nan=False)),
        )
