"""Recording ownership in PostgreSQL. Use an autocommit connection per coordinator."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS radio.harvest_control(
 plan text, node text, mode text NOT NULL CHECK(mode IN ('resume','pause','drain','stop')),
 PRIMARY KEY(plan,node));
CREATE TABLE IF NOT EXISTS radio.harvest_job(
 plan text, ordinal int CHECK(ordinal>0), cost double precision NOT NULL,
 memory_mib int NOT NULL CHECK(memory_mib>0), threads int NOT NULL CHECK(threads>0),
 phase int NOT NULL, only_node text, gpu boolean NOT NULL,
 state text NOT NULL CHECK(state IN ('ready','running','done','error')),
 node text, attempt bigint NOT NULL DEFAULT 0, heartbeat timestamptz, expires timestamptz,
 digest text, error text, loaded timestamptz, legacy_id bigint, artifact bigint,
 PRIMARY KEY(plan,ordinal),
 CHECK ((state='done')=(digest IS NOT NULL)),
 CHECK ((state='running')=(expires IS NOT NULL)));
CREATE INDEX IF NOT EXISTS harvest_available ON radio.harvest_job(plan,ordinal)
 WHERE state IN ('ready','running');
CREATE INDEX IF NOT EXISTS harvest_load ON radio.harvest_job(plan,ordinal)
 WHERE state='done' AND loaded IS NULL;
"""


def node_name(name):
    """Accept short operator labels only, reserving the empty string for plan control."""
    if not re.fullmatch("[a-z][a-z0-9_-]{0,23}", name):
        raise ValueError("invalid node label")
    return name


def read_plan(path: Path, release: str):
    """Bind ordinal, policy and decoder release to a single queue identity."""
    raw = path.read_bytes()
    if not release:
        raise ValueError("missing release")
    plan = hashlib.sha256(release.encode() + b"\0" + raw).hexdigest()
    entries = [json.loads(line) for line in raw.splitlines()]
    seen = set()
    for row in entries:
        path = Path(row["metadata"])
        if not path.is_absolute() or path in seen or not row["channels"]:
            raise ValueError("expected unique absolute recordings with channels")
        seen.add(path)
        if row.get("only_node") is not None:
            node_name(row["only_node"])
        if (
            type(row["memory_mib"]) is not int
            or row["memory_mib"] < 1
            or not 1 <= row.get("sensor_workers", 1) <= 8
            or type(row.get("gpu", False)) is not bool
        ):
            raise ValueError("invalid admission settings")
    if not entries:
        raise ValueError("empty plan")
    return plan, entries


def seed(pg, plan, entries, completed):
    """Install a whole plan paused. Never reset an earlier attempt or a loaded mark."""
    with pg.transaction():
        pg.execute(SCHEMA, prepare=False)
        pg.execute("INSERT INTO radio.harvest_control VALUES(%s,'','pause')", (plan,))
        phase = 0
        with pg.cursor().copy("""COPY radio.harvest_job
         (plan,ordinal,cost,memory_mib,threads,phase,only_node,gpu,state,digest,legacy_id)
         FROM STDIN""") as copy:
            for i, row in enumerate(entries, 1):
                threads = row.get("sensor_workers", 1)
                if threads > 1:
                    phase = 1
                digest, legacy = completed.get(i, (None, None))
                copy.write_row(
                    (
                        plan,
                        i,
                        row.get("cost", 1),
                        row["memory_mib"],
                        threads,
                        phase,
                        row.get("only_node"),
                        row.get("gpu", False),
                        "done" if digest else "ready",
                        digest,
                        legacy,
                    )
                )


@dataclass(frozen=True)
class Lease:
    """The attempt is a fence. A completed file may survive a lease renewal outage."""

    ordinal: int
    attempt: int
    memory: int
    threads: int
    phase: int


def control(pg, plan, node, mode):
    """A global hold takes precedence over a node resume and vice versa."""
    with pg.transaction():
        if not pg.execute(
            "SELECT 1 FROM radio.harvest_control WHERE plan=%s AND node='' FOR UPDATE", (plan,)
        ).fetchone():
            raise ValueError("plan has not been seeded")
        pg.execute(
            """INSERT INTO radio.harvest_control VALUES(%s,%s,%s)
        ON CONFLICT(plan,node) DO UPDATE SET mode=excluded.mode""",
            (plan, node, mode),
        )


def mode_of(pg, plan, node):
    rows = dict(
        pg.execute(
            """SELECT node,mode FROM radio.harvest_control
        WHERE plan=%s AND node IN ('',%s) FOR SHARE""",
            (plan, node),
        )
    )
    if "" not in rows:
        raise ValueError("plan has not been seeded")
    return max(rows.values(), key=("resume", "drain", "pause", "stop").index)


def claim(pg, plan, cfg, active):
    """Do not fill small holes by skipping a node's next large recording."""
    node = cfg["node"]
    if len(active) >= cfg["workers"]:
        return None
    with pg.transaction():
        if mode_of(pg, plan, node) != "resume":
            return None
        row = pg.execute(
            """SELECT ordinal,memory_mib,threads,phase FROM radio.harvest_job
          WHERE plan=%s AND (only_node IS NULL OR only_node=%s) AND (NOT gpu OR %s)
          AND memory_mib<=%s AND threads<=%s AND ordinal<>ALL(%s::int[]) AND
          (state='ready' OR (state='running' AND expires<=clock_timestamp()))
          ORDER BY ordinal LIMIT 1 FOR UPDATE SKIP LOCKED""",
            (
                plan,
                node,
                cfg["gpu"],
                cfg["budget_mib"],
                cfg["threads"],
                [x.ordinal for x in active],
            ),
        ).fetchone()
        if row is None:
            return None
        ordinal, memory, threads, phase = row
        if (
            memory + sum(x.memory for x in active) > cfg["budget_mib"]
            or threads + sum(x.threads for x in active) > cfg["threads"]
            or any(x.phase != phase for x in active)
        ):
            return None
        attempt = pg.execute(
            """UPDATE radio.harvest_job SET state='running',
          node=%s,attempt=attempt+1,heartbeat=clock_timestamp(),
          expires=clock_timestamp()+%s*interval '1 second',error=NULL
          WHERE plan=%s AND ordinal=%s RETURNING attempt""",
            (node, cfg["lease_seconds"], plan, ordinal),
        ).fetchone()[0]
        return Lease(ordinal, attempt, memory, threads, phase)


def heartbeat(pg, plan, cfg, active):
    """Renew the complete set at once. A missed deadline cannot resurrect a lease."""
    if not active:
        return set()
    return set(
        pg.execute(
            """UPDATE radio.harvest_job j SET heartbeat=clock_timestamp(),
        expires=clock_timestamp()+%s*interval '1 second'
        FROM unnest(%s::int[],%s::bigint[]) AS a(n,k)
        WHERE plan=%s AND j.ordinal=a.n AND j.attempt=a.k AND node=%s
        AND state='running' AND expires>clock_timestamp() RETURNING ordinal,attempt""",
            (
                cfg["lease_seconds"],
                [x.ordinal for x in active],
                [x.attempt for x in active],
                plan,
                cfg["node"],
            ),
        )
    )


def finish(pg, plan, node, ordinal, attempt, *, digest=None, error=None):
    """One winner, including when the client missed the commit acknowledgement."""
    state = "done" if digest else "error" if error else "ready"
    with pg.transaction():
        updated = pg.execute(
            """UPDATE radio.harvest_job SET state=%s,
            digest=%s,artifact=%s,error=%s,expires=NULL
            WHERE plan=%s AND ordinal=%s AND node=%s AND attempt=%s
            AND state='running' AND expires>clock_timestamp()""",
            (state, digest, attempt if digest else None, error, plan, ordinal, node, attempt),
        )
        if updated.rowcount:
            return True
        if not digest:
            return False
        return bool(
            pg.execute(
                """SELECT 1 FROM radio.harvest_job WHERE plan=%s
            AND ordinal=%s AND state='done' AND node=%s AND artifact=%s AND digest=%s""",
                (plan, ordinal, node, attempt, digest),
            ).fetchone()
        )


def recover(pg, plan, node, ordinal, attempt, digest):
    """Reclaim an expired, already published attempt only if nobody has replaced it."""
    with pg.transaction():
        if finish(pg, plan, node, ordinal, attempt, digest=digest):
            return True
        return bool(
            pg.execute(
                """UPDATE radio.harvest_job SET state='done',digest=%s,
            artifact=attempt,attempt=attempt+1,expires=NULL WHERE plan=%s AND ordinal=%s
            AND state='running' AND expires<=clock_timestamp() AND node=%s AND attempt=%s""",
                (digest, plan, ordinal, node, attempt),
            ).rowcount
        )


def counts(pg, plan):
    """Return queue totals without input names or decoded content."""
    return dict(
        pg.execute(
            """SELECT state,count(*) FROM radio.harvest_job
      WHERE plan=%s GROUP BY state UNION ALL SELECT 'loaded',count(*) FROM radio.harvest_job
      WHERE plan=%s AND loaded IS NOT NULL""",
            (plan, plan),
        )
    )
