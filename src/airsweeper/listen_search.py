"""Optional offline search replica. SQLite stays authoritative and is opened read-only."""

import argparse
import hashlib
import importlib
import json
import os
import stat
import sys
import time
from contextlib import closing, contextmanager
from itertools import batched
from pathlib import Path

from airsweeper import listen_store, telemetry
from airsweeper.listen_metadata import normalise


def private(path: Path) -> str:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("private settings required")
    return path.read_text().strip()


@contextmanager
def activity(command, delay=0):
    totals = [0, 0]
    telemetry.update(seconds_waiting=delay)
    job = telemetry.start(kind="command")
    job.phase("load")
    start = time.monotonic()
    try:
        with job.reader(command):
            yield totals
    except BaseException:
        job.finish(error=RuntimeError("search batch failed"))
        raise
    else:
        read, written = totals
        job.stage("load", time.monotonic() - start, decoder=command, passed=read)
        job.stage("gate", 0, decoder=command, passed=read - written)
        job.stage("write", 0, decoder=command, passed=written, results=written)
        job.outcome(command, written)
        job.rows(written)
        job.finish()


def _sql(name):
    return Path(__file__).with_name("listen_" + name + ".sql").read_text()


def initialise(pg):
    pg.execute("SET search_path=radio,public")
    pg.execute("SET TIME ZONE 'UTC'")
    with pg.transaction():
        pg.execute("SELECT pg_advisory_xact_lock(119323301)")
        if pg.execute("SELECT to_regclass('radio.search_version')").fetchone()[0] is None:
            if pg.execute("SELECT current_schema()").fetchone()[0] != "radio":
                raise ValueError("prepare the radio schema first")
            if pg.execute("SELECT to_regclass('radio.event')").fetchone()[0] is None:
                pg.execute(_sql("search"), prepare=False)
            elif pg.execute("SELECT EXISTS(SELECT FROM radio.event)").fetchone()[0]:
                raise ValueError("unversioned populated replica")
            pg.execute(_sql("replica"), prepare=False)
        if pg.execute("SELECT max(version) FROM radio.search_version").fetchone()[0] != 1:
            raise ValueError("unsupported schema")


def _rows(db, table):
    query = f"SELECT * FROM {table}"
    if (
        table == "calls"
        and db.execute("SELECT 1 FROM sqlite_schema WHERE name='automatic_search'").fetchone()
    ):
        query = """SELECT c.*,d.text AS transcript FROM calls c
        LEFT JOIN automatic_search d ON d.call=c.id AND c.encrypted=0"""
    if table == "messages":
        query = """SELECT m.*,p.latitude,p.longitude,p.altitude,p.speed,p.course,p.format,p.call
                 FROM messages m LEFT JOIN positions p ON p.message=m.id"""
    for row in db.execute(query):
        doc = dict(row)
        if doc.get("transcript") is None:
            doc.pop("transcript", None)
        if doc.get("raw") is not None:
            doc["raw"] = doc["raw"].hex()
        fields = normalise(json.loads(doc.pop("fields")), doc["protocol"], table)
        key = doc["event_key"]
        body = json.dumps(doc, sort_keys=True, allow_nan=False)
        detail = json.dumps(fields, sort_keys=True, allow_nan=False)
        # Refresh existing position replicas once when the unit mapping changes.
        version = "position-v2:" if doc.get("latitude") is not None else ""
        digest = hashlib.sha256((version + body + detail).encode()).hexdigest()
        kind = {
            "observations": "signal",
            "calls": "call",
            "messages": "message" if doc.get("text") else "frame",
        }[table]
        yield (
            key[:32],
            digest,
            doc["recording"],
            doc["protocol"],
            fields.get("decoder") or doc.get("decoder") or doc["protocol"],
            fields.get("decoder_version") or doc.get("version"),
            kind,
            key,
            doc["utc"],
            doc["frequency_hz"],
            body,
            detail,
            doc["run"],
        )


def _source(path: Path):
    return hashlib.sha256(os.fsencode(path.resolve())).hexdigest()


def _replace_recording(pg, owner, rid, digest):
    """A sealed recording owns the entire batch. Nothing else can share its rows."""
    prior = pg.execute(
        "SELECT recording_id FROM harvest_source WHERE source=%s", (owner,)
    ).fetchone()
    if prior and prior[0] != rid:
        raise ValueError("recording identity changed")
    pg.execute(
        """INSERT INTO harvest_source VALUES(%s,%s,%s)
        ON CONFLICT(source) DO UPDATE SET digest=excluded.digest""",
        (owner, rid, digest),
    )
    if prior:
        pg.execute(
            """CREATE TEMP TABLE removed ON COMMIT DROP AS
              SELECT id FROM event WHERE recording_id=%s""",
            (rid,),
        )
        pg.execute("""INSERT INTO harvest_transcript SELECT e.event_key,d.text,d.text_hash
            FROM removed r JOIN event e ON r.id=e.id JOIN document d ON d.event_id=e.id
            WHERE d.part='transcript' AND e.kind='call' AND NOT e.encrypted
            ON CONFLICT(event_key) DO UPDATE SET body=excluded.body,body_hash=excluded.body_hash""")
        pg.execute("""CREATE TEMP TABLE affected_party ON COMMIT DROP AS
            SELECT DISTINCT party_id FROM event_party JOIN removed ON removed.id=event_id""")
        pg.execute("DELETE FROM event USING removed WHERE event.id=removed.id")
        pg.execute("DELETE FROM batch WHERE recording_id=%s", (rid,))
    _, start, sql = _sql("fill").partition("-- Begin typed events")
    body, boundary, remaining = sql.partition("-- Hourly rollup")
    _, parties, remaining = remaining.partition("-- Repair parties")
    repair, end, _ = remaining.partition("-- Whole replica cleanup")
    if not all((start, boundary, parties, end)):
        raise ValueError("missing scoped import boundary")
    pg.execute(body, prepare=False)
    pg.execute("""INSERT INTO batch(recording_id,decoder_id,source_key,rows)
          SELECT rid,did,min(event_key),count(*) FROM ready GROUP BY rid,did;
        INSERT INTO document(event_id,part,t,freq_hz,protocol_id,text,text_hash)
          SELECT r.eid,'transcript',r.t,r.hz,r.pid,h.body,h.body_hash
          FROM ready r JOIN harvest_transcript h USING(event_key)
          WHERE kind='call' AND v->>'encrypted'='0' ON CONFLICT(event_id,part) DO NOTHING""")
    if prior:
        pg.execute(repair, prepare=False)


def sync(
    pg,
    path: Path,
    *,
    invalidated: set[str] | None = None,
    recording: int | None = None,
    owner: str | None = None,
    part: str = "all",
    digest: str | None = None,
    layers=None,
):
    """For a sealed recording, scope the source and every input table together."""
    if (recording is not None or part != "all") and not owner:
        raise ValueError("scoped recording needs an independent owner")
    source = owner or _source(path)
    counts = [0, 0, 0]
    with (
        telemetry.queued(),
        closing(listen_store._open(path, read_only=True, immutable=bool(owner))) as db,
        pg.transaction(),
    ):
        pg.execute("SELECT pg_advisory_xact_lock(119323301)")
        cluster = pg.execute("SELECT to_regclass('radio.harvest_source')").fetchone()[0] is not None
        if bool(owner) != cluster:
            raise ValueError("use a separate schema for single-source recordings")
        if owner and (not digest or part != "events"):
            raise ValueError("need a sealed calls and messages source")
        if (
            owner
            and pg.execute(
                "SELECT 1 FROM harvest_source WHERE source=%s AND digest=%s", (owner, digest)
            ).fetchone()
        ):
            return counts
        if layers:
            from .harvest.overlay import project

            if not owner or recording is not None:
                raise ValueError("reader sources require a dedicated recording owner")
            project(db, layers)
        elif recording is not None:
            # Filtering views keep message positions and call transcripts on the ordinary import path.
            for table in ("recordings", "calls", "messages", "observations"):
                field = "id" if table == "recordings" else "recording"
                db.execute(
                    f"CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} WHERE {field}={int(recording)}"
                )
        if owner and db.execute("SELECT count(*) FROM recordings").fetchone()[0] != 1:
            raise ValueError("expected one recording")
        db.execute("BEGIN")
        if db.execute("pragma user_version").fetchone()[0] != 2:
            raise ValueError("upgrade SQLite with the writer first")
        pg.execute("""CREATE TEMP TABLE seen(uid uuid PRIMARY KEY) ON COMMIT DROP;
            CREATE TEMP TABLE changed(uid uuid PRIMARY KEY) ON COMMIT DROP;
            CREATE TEMP TABLE incoming(uid uuid PRIMARY KEY,digest text,rid int,protocol text,reader text,version text,
               kind event_kind,event_key text,t timestamptz,hz bigint,v jsonb,f jsonb) ON COMMIT DROP;""")
        runs = {r["id"]: dict(r) for r in db.execute("select * from runs")}
        # A changed row remains pending until the replica transaction commits.
        produced = (
            dict(db.execute("SELECT id,unixepoch(coalesce(ended,started)) FROM runs"))
            if telemetry.enabled()
            else {}
        )
        oldest = time.time()
        pg.execute("DELETE FROM import_run WHERE source=%s", (source,))
        with pg.cursor().copy("COPY import_run FROM STDIN") as copy:
            for i, run in runs.items():
                copy.write_row((source, i, json.dumps(run)))
        recs = {}
        for r in db.execute("""SELECT r.*,identity.uid,identity.location,coalesce(r.start,
            (select min(utc) from messages where recording=r.id),
            (select min(utc) from calls where recording=r.id),
            (select min(utc) from observations where recording=r.id)) origin FROM recordings r
            LEFT JOIN recording_identity identity ON identity.recording=r.id"""):
            if not r["origin"]:
                continue
            uid = r["uid"] or hashlib.sha256(r["path"].encode()).hexdigest()
            if len(uid) != 64 or not all(c in "0123456789abcdef" for c in uid):
                uid = hashlib.sha256(uid.encode()).hexdigest()
            recs[r["id"]] = pg.execute(
                """INSERT INTO recording(uid,path,radio,start,seconds,centre_hz,rate)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(uid) DO UPDATE SET path=excluded.path,
                radio=excluded.radio,start=excluded.start,seconds=excluded.seconds,
                centre_hz=excluded.centre_hz,rate=excluded.rate RETURNING id""",
                (
                    uid[:32],
                    r["location"] or r["path"],
                    r["radio"],
                    r["origin"],
                    r["seconds"],
                    r["centre_hz"],
                    r["rate"],
                ),
            ).fetchone()[0]
        tables = {"events": ("messages", "calls"), "all": ("messages", "calls", "observations")}
        for table in tables[part]:
            for chunk in batched(_rows(db, table), 2048, strict=False):
                stamp = max(path.stat().st_mtime, _wal_time(path))
                with activity("sync", max(0, time.time() - stamp)) as totals, pg.cursor() as cur:
                    keys = [v[0] for v in chunk]
                    past = {}
                    if not owner:
                        past = {
                            uid.hex: d
                            for uid, d in cur.execute(
                                "SELECT uid,digest FROM import_source WHERE source=%s AND uid=ANY(%s::uuid[])",
                                (source, keys),
                            )
                        }
                        with cur.copy("COPY seen FROM STDIN") as copy:
                            for key in keys:
                                copy.write_row((key,))
                    changed = [item for item in chunk if past.get(item[0]) != item[1]]
                    if changed:
                        if produced:
                            oldest = min(
                                oldest, min(produced.get(item[-1]) or oldest for item in changed)
                            )
                            telemetry.oldest(oldest)
                        with cur.copy("COPY incoming FROM STDIN") as copy:
                            for v in changed:
                                copy.write_row(
                                    (
                                        *v[:2],
                                        recs[v[2]],
                                        v[3],
                                        v[4],
                                        v[5] or runs[v[-1]]["version"],
                                        *v[6:-1],
                                    )
                                )
                    totals[:] = [len(keys), len(changed)]
                    counts[0] += len(keys)
                    counts[1] += len(changed)
        if not owner and db.execute("pragma foreign_key_check").fetchone():
            raise ValueError("inconsistent source")
        db.rollback()
        if owner:
            if len(recs) != 1:
                raise ValueError("recording lacks a start time")
            _replace_recording(pg, owner, next(iter(recs.values())), digest)
            if layers:
                # A move imports several recordings before its outer transaction commits.
                # Release this import's scratch space before the next one uses the names.
                pg.execute("""DROP TABLE IF EXISTS pg_temp.seen, pg_temp.changed, pg_temp.incoming,
                    pg_temp.removed, pg_temp.affected_party, pg_temp.ready, pg_temp.people, pg_temp.owners""")
            return counts
        pg.execute(
            """INSERT INTO import_source SELECT %s,uid,digest FROM incoming
          ON CONFLICT(source,uid) DO UPDATE SET digest=excluded.digest""",
            (source,),
        )
        # Another database may hold a different version of the same event.
        # Once an owner leaves, every surviving owner must replay its version.
        survivors = pg.execute(
            """UPDATE import_source i SET digest=NULL FROM import_source old
               WHERE old.source=%s AND i.uid=old.uid AND i.source<>old.source
               AND NOT EXISTS (SELECT FROM seen WHERE uid=old.uid)
               RETURNING i.source""",
            (source,),
        )
        if invalidated is not None:
            invalidated.update(row[0] for row in survivors)
        counts[2] = pg.execute(
            """WITH gone AS (DELETE FROM import_source WHERE source=%s AND NOT EXISTS
            (SELECT FROM seen WHERE uid=import_source.uid) RETURNING uid)
            INSERT INTO changed SELECT uid FROM gone WHERE NOT EXISTS
            (SELECT FROM import_source i WHERE i.uid=gone.uid AND i.source<>%s)""",
            (source, source),
        ).rowcount
        calls_changed = False
        if counts[1] or counts[2]:
            if pg.execute("""SELECT EXISTS(SELECT FROM incoming i JOIN event e ON i.uid=e.uid
                         WHERE i.event_key<>e.event_key)""").fetchone()[0]:
                raise ValueError("event key collision")
            pg.execute("INSERT INTO changed SELECT uid FROM incoming")
            calls_changed = pg.execute("""SELECT EXISTS(SELECT FROM incoming WHERE kind='call')
                OR EXISTS(SELECT FROM changed JOIN event USING(uid) WHERE kind='call')""").fetchone()[
                0
            ]
            pg.execute(_sql("fill"), prepare=False)
        if pg.execute("SELECT to_regclass('radio.event_uid')").fetchone()[0] is None:
            pg.execute(_sql("indexes"), prepare=False)
        from airsweeper.listen_conversations import VERSION, rebuild

        # Keep the idle sync loop read-only for an up-to-date conversation index.
        if (
            calls_changed
            or pg.execute("SELECT to_regclass('radio.conversations')").fetchone()[0] is None
            or pg.execute("SELECT version FROM conversations LIMIT 1").fetchone()
            not in (None, (VERSION,))
        ):
            rebuild(pg, replica=True)
    if not counts[0]:
        with activity("sync"):
            pass
    return counts


def _wal_time(path):
    try:
        return Path(str(path) + "-wal").stat().st_mtime
    except FileNotFoundError:
        return 0


def command(argv):
    parser = argparse.ArgumentParser(prog="airsweeper listen " + argv[0])
    parser.add_argument("--dsn-file", required=True, type=Path)
    parser.add_argument("--loop", type=int, default=0, metavar="SECONDS")
    if argv[0] == "sync":
        parser.add_argument("--database", action="append", required=True, type=Path)
    else:
        parser.add_argument("--settings", required=True, type=Path)
        parser.add_argument(
            "--execute", action="store_true", help="permit text to leave the database"
        )
    args = parser.parse_args(argv[1:])
    if args.loop < 0:
        parser.error("use a nonnegative interval")
    telemetry.init("radio-" + argv[0], instance="main", source=__file__, decoders=("sync", "embed"))
    try:
        pg = importlib.import_module("psycopg")
        with pg.connect(private(args.dsn_file), autocommit=True, connect_timeout=12) as conn:
            if argv[0] == "sync":
                initialise(conn)
            while True:
                if argv[0] == "sync":
                    invalidated: set[str] = set()
                    for path in args.database:
                        read, written, removed = sync(conn, path, invalidated=invalidated)
                        invalidated.discard(_source(path))
                        print(
                            "read",
                            read,
                            "written",
                            written,
                            "skipped",
                            read - written,
                            "removed",
                            removed,
                            flush=True,
                        )
                    # A later deletion can invalidate an earlier input. Re-read
                    # just those paths before returning even in single-pass use.
                    for path in args.database:
                        if _source(path) in invalidated:
                            sync(conn, path)
                else:
                    from airsweeper.listen_embed import embed

                    embed(conn, json.loads(private(args.settings)), args.execute)
                if not args.loop:
                    return 0
                time.sleep(args.loop)
    except Exception as exc:  # noqa: BLE001 - never echo client exceptions or statements
        # Neither database diagnostics nor response bodies are safe to print.
        telemetry.start(kind="command").finish(error=RuntimeError("search operation failed"))
        print("search operation failed", type(exc).__name__, file=sys.stderr)
        return 1
    finally:
        telemetry.shutdown()
