"""Import calls and messages. Observations remain in the sealed recordings."""

import hashlib
import time
from contextlib import nullcontext
from pathlib import Path

from airsweeper import listen_search
from airsweeper.listen_conversations import rebuild

from . import bundles
from .leases import PlanError

TRUST = """NOT EXISTS(SELECT FROM radio.harvest_control c WHERE c.plan=j.plan AND c.node=j.node AND c.hold_load)"""


def initialise(pg):
    """Choose the recording-local index only on an empty, dedicated replica."""
    listen_search.initialise(pg)
    with pg.transaction():
        pg.execute("SELECT pg_advisory_xact_lock(119323301)")
        if pg.execute("SELECT to_regclass('radio.harvest_source')").fetchone()[0]:
            return
        if pg.execute(
            "SELECT EXISTS(SELECT FROM event) OR EXISTS(SELECT FROM import_source)"
        ).fetchone()[0]:
            raise PlanError("need a dedicated empty replica")
        if pg.execute("SELECT to_regclass('radio.event_uid')").fetchone()[0]:
            pg.execute("DROP INDEX event_uid")
            pg.execute("CREATE UNIQUE INDEX event_uid ON event(recording_id,uid)")
        else:
            pg.execute(
                listen_search._sql("indexes").replace(
                    "event_uid ON event(uid)", "event_uid ON event(recording_id,uid)"
                ),
                prepare=False,
            )
        pg.execute("""CREATE TABLE harvest_source(source text PRIMARY KEY,
           recording_id int UNIQUE NOT NULL REFERENCES recording ON DELETE CASCADE,digest text NOT NULL)""")


def refresh(pg, plan, *, final=False, rollup=False):
    """Group live calls and refresh hourly counts at finalisation or a move batch boundary."""
    initialise(pg)
    with pg.transaction():
        pg.execute("SELECT pg_advisory_xact_lock(119323301)")
        if final or rollup:
            if (
                final
                and not pg.execute(
                    "SELECT bool_and(loaded IS NOT NULL) FROM radio.harvest_job WHERE plan=%s",
                    (plan,),
                ).fetchone()[0]
            ):
                raise PlanError("finish loading this plan first")
            pg.execute("""DELETE FROM activity_hour;
                 INSERT INTO activity_hour SELECT date_trunc('hour',t),protocol_id,
                 (freq_hz/1000000)::smallint,kind,count(*),coalesce(sum(seconds),0)
                 FROM event GROUP BY 1,2,3,4""")
        rebuild(pg, replica=True)


def clips(pg, plan, path):
    """A closed single-node clip store is a separate replayable source for this plan."""
    initialise(pg)
    digest = bundles.sha(path)
    with bundles.immutable(path) as db:
        if db.execute("SELECT 1 FROM work WHERE state!='done'").fetchone() or db.execute(
            "pragma quick_check"
        ).fetchall() != [("ok",)]:
            raise PlanError("unfinished clip store")
        for (rid,) in db.execute("SELECT id FROM recordings ORDER BY id"):
            source = hashlib.sha256(f"clips:{plan}:{rid}".encode()).hexdigest()
            listen_search.sync(pg, path, recording=rid, owner=source, part="events", digest=digest)


def consume(pg, cfg, plan, legacy, load, ordinal=None):
    """The recording and loaded mark commit together. One bad recording cannot block another."""
    if load:
        initialise(pg)
    snapshot = None
    checked = failed = 0
    grouped = time.monotonic()
    condition = f" AND loaded IS NULL AND {TRUST}" if load else ""
    results = pg.execute(
        f"""SELECT ordinal,digest,artifact,legacy_id FROM radio.harvest_job j
       WHERE plan=%s AND state='done' AND (%s::int IS NULL OR ordinal=%s)
       {condition} ORDER BY legacy_id IS NULL,ordinal""",
        (plan, ordinal, ordinal),
    ).fetchall()
    if ordinal and not results and not load:
        raise PlanError("no completed result")
    for i, digest, artifact, rid in results:
        try:
            if rid is not None:
                if not legacy:
                    raise PlanError("provide the frozen legacy store with --legacy")
                source = legacy.absolute()
                if snapshot is None:
                    snapshot = bundles.sha(source)
                if digest != snapshot:
                    raise PlanError("legacy store changed")
            else:
                folder = Path(cfg["results"]) / plan / str(i) / str(artifact)
                if not load:
                    bundles.verify(folder, digest)
                source = folder / "harvest.db"
            if load:
                spool = Path(cfg["spool"]) if cfg.get("spool") else None
                if spool:
                    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
                context = (
                    nullcontext(source)
                    if rid is not None
                    else bundles.private_copy(folder, digest, spool, cfg.get("floor_bytes", 0))
                )
                with context as local, pg.transaction():
                    if not pg.execute(
                        f"""SELECT 1 FROM radio.harvest_job j WHERE plan=%s AND ordinal=%s
                       AND digest=%s {condition} FOR UPDATE""",
                        (plan, i, digest),
                    ).fetchone():
                        continue
                    key = hashlib.sha256(f"recording:{plan}:{i}".encode()).hexdigest()
                    listen_search.sync(
                        pg, local, recording=rid, owner=key, part="events", digest=digest
                    )
                    pg.execute(
                        "UPDATE radio.harvest_job SET loaded=clock_timestamp(),load_error=NULL WHERE plan=%s AND ordinal=%s",
                        (plan, i),
                    )
            checked += 1
        except Exception as exc:
            if not load:
                raise
            # Public CLI refusals retain their previous class token in status.
            error = "ValueError" if type(exc) is PlanError else type(exc).__name__
            pg.execute(
                """UPDATE radio.harvest_job SET load_error=%s WHERE plan=%s AND ordinal=%s
                         AND digest=%s AND loaded IS NULL""",
                (error, plan, i, digest),
            )
            failed += 1
        if load and time.monotonic() - grouped >= 3600:
            refresh(pg, plan)
            grouped = time.monotonic()
    print("loaded" if load else "verified", checked, "failed", failed)


def compare(pg, cfg, plan, legacy, clips_path):
    """Read the sealed stores again and compare both kinds for each independent source."""
    initialise(pg)

    def check(path, rid, key):
        with bundles.immutable(path) as db:
            expected = tuple(
                db.execute(f"SELECT count(*) FROM {table} WHERE recording=?", (rid,)).fetchone()[0]
                for table in ("calls", "messages")
            )
        actual = pg.execute(
            """SELECT count(*) FILTER(WHERE e.kind='call'),count(*) FILTER(WHERE e.kind IN ('message','frame'))
           FROM harvest_source i LEFT JOIN event e USING(recording_id) WHERE i.source=%s GROUP BY i.source""",
            (hashlib.sha256(key.encode()).hexdigest(),),
        ).fetchone()
        if actual != expected:
            raise PlanError("recording totals differ")
        return expected

    totals = [0, 0]
    prior = None
    for i, digest, artifact, rid in pg.execute(
        """SELECT ordinal,digest,artifact,legacy_id FROM radio.harvest_job WHERE plan=%s ORDER BY ordinal""",
        (plan,),
    ).fetchall():
        if rid is not None:
            if prior is None:
                prior = bundles.sha(legacy)
            if digest != prior:
                raise PlanError("wrong snapshot")
            context = nullcontext(legacy)
        else:
            folder = Path(cfg["results"]) / plan / str(i) / str(artifact)
            context = bundles.private_copy(folder, digest, cfg["spool"], cfg["floor_bytes"])
        with context as local:
            values = check(local, rid or 1, f"recording:{plan}:{i}")
            totals = [a + b for a, b in zip(totals, values, strict=True)]
    if clips_path:
        with bundles.immutable(clips_path) as db:
            for (rid,) in db.execute("SELECT id FROM recordings"):
                values = check(clips_path, rid, f"clips:{plan}:{rid}")
                totals = [a + b for a, b in zip(totals, values, strict=True)]
    print("calls", totals[0], "messages", totals[1])
