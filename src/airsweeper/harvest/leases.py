"""Recording ownership in PostgreSQL. Use an autocommit connection per coordinator."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS radio.harvest_control(
 plan text, node text, mode text NOT NULL CHECK(mode IN ('resume','pause','drain','stop')),
 hold_load boolean NOT NULL DEFAULT false,
 PRIMARY KEY(plan,node));
CREATE TABLE IF NOT EXISTS radio.harvest_transcript(
 event_key text PRIMARY KEY, body text NOT NULL, body_hash uuid NOT NULL);
CREATE TABLE IF NOT EXISTS radio.harvest_job(
 plan text, ordinal int CHECK(ordinal>0), cost double precision NOT NULL,
 memory_mib int NOT NULL CHECK(memory_mib>0), threads int NOT NULL CHECK(threads>0),
 only_node text, resume_node text, seconds double precision NOT NULL DEFAULT 0,
 fetched bigint DEFAULT 0, published bigint DEFAULT 0, accepted timestamptz,
 state text NOT NULL CHECK(state IN ('kept','ready','running','done','error')),
 node text, attempt bigint NOT NULL DEFAULT 0, heartbeat timestamptz, expires timestamptz,
 load_error text, crashes int DEFAULT 0,
 digest text, error text, loaded timestamptz, legacy_id bigint, artifact bigint,
 PRIMARY KEY(plan,ordinal),
 CHECK ((state='done')=(digest IS NOT NULL)),
 CHECK ((state='running')=(expires IS NOT NULL)));
CREATE INDEX IF NOT EXISTS harvest_available ON radio.harvest_job(plan,ordinal)
 WHERE state IN ('ready','running');
CREATE INDEX IF NOT EXISTS harvest_load ON radio.harvest_job(plan,ordinal)
 WHERE state='done' AND loaded IS NULL;
"""


class PlanError(ValueError):
    """An operator-facing refusal. Never include private values or raw exception text."""


def adopt(pg, plan, completed):
    """Release incomplete reservations only after validating the entire closed snapshot."""
    with pg.transaction():
        held = {
            i
            for (i,) in pg.execute(
                "SELECT ordinal FROM radio.harvest_job WHERE plan=%s AND state='kept' FOR UPDATE",
                (plan,),
            )
        }
        if not held or completed.keys() - held:
            raise PlanError(f"unexpected snapshot ordinals {sorted(completed.keys() - held)}")
        with pg.cursor() as cur:
            cur.executemany(
                """UPDATE radio.harvest_job SET state='done',digest=%s,legacy_id=%s
                        WHERE plan=%s AND ordinal=%s""",
                [(digest, rid, plan, i) for i, (digest, rid) in completed.items()],
            )
        pg.execute(
            "UPDATE radio.harvest_job SET state='ready' WHERE plan=%s AND state='kept'", (plan,)
        )


def node_name(name):
    """Accept short operator labels only, reserving the empty string for plan control."""
    if not isinstance(name, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,23}", name):
        raise PlanError("invalid node label")
    return name


def read_plan(path: Path, release: str):
    """Bind ordinal, policy and decoder release to a single queue identity."""
    raw = path.read_bytes()
    if not release:
        raise PlanError("missing release")
    plan = hashlib.sha256(release.encode() + b"\0" + raw).hexdigest()
    entries = [json.loads(line) for line in raw.splitlines()]
    seen = set()
    for row in entries:
        path = Path(row["metadata"])
        if not path.is_absolute() or path in seen or not row["channels"]:
            raise PlanError("expected unique absolute recordings with channels")
        seen.add(path)
        if row.get("only_node") is not None:
            node_name(row["only_node"])
        if (
            type(row["memory_mib"]) is not int
            or row["memory_mib"] < 1
            or not 1 <= row.get("sensor_workers", 1) <= 8
        ):
            raise PlanError("invalid admission settings")
    if not entries:
        raise PlanError("empty plan")
    return plan, entries


def seed(pg, plan, entries, completed, *, nodes=None, kept=()):
    """Install a whole plan paused. Never reset an earlier attempt or a loaded mark."""
    if any(type(i) is not int or not 1 <= i <= len(entries) or i in completed for i in kept):
        raise PlanError("invalid kept list")
    with pg.transaction():
        pg.execute(SCHEMA, prepare=False)
        pg.execute("INSERT INTO radio.harvest_control VALUES(%s,'','pause')", (plan,))
        with pg.cursor().copy("""COPY radio.harvest_job
         (plan,ordinal,cost,memory_mib,threads,only_node,state,digest,legacy_id,seconds)
         FROM STDIN""") as copy:
            for i, row in enumerate(entries, 1):
                if nodes is not None and not capacity(row, nodes):
                    raise PlanError(f"no eligible node at ordinal {i}")
                threads = row.get("sensor_workers", 1)
                digest, legacy = completed.get(i, (None, None))
                copy.write_row(
                    (
                        plan,
                        i,
                        row.get("cost", 1),
                        row["memory_mib"],
                        threads,
                        row.get("only_node"),
                        "done" if digest else "kept" if i in kept else "ready",
                        digest,
                        legacy,
                        row.get("seconds") or 0,
                    )
                )


@dataclass(frozen=True)
class Lease:
    """The attempt is a fence. A completed file may survive a lease renewal outage."""

    ordinal: int
    attempt: int
    memory: int
    threads: int


def control(pg, plan, node, mode):
    """A global hold takes precedence over a node resume and vice versa."""
    with pg.transaction():
        if not pg.execute(
            "SELECT 1 FROM radio.harvest_control WHERE plan=%s AND node='' FOR UPDATE", (plan,)
        ).fetchone():
            raise PlanError("plan has not been seeded")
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
        raise PlanError("plan has not been seeded")
    return max(rows.values(), key=("resume", "drain", "pause", "stop").index)


def claim(pg, plan, cfg, active, *, takeover=False):
    """Do not fill small holes by skipping a node's next large recording."""
    node = cfg["node"]
    if len(active) >= cfg["workers"]:
        return None
    with pg.transaction():
        if mode_of(pg, plan, node) != "resume":
            return None
        row = pg.execute(
            """SELECT ordinal,memory_mib,threads FROM radio.harvest_job
          WHERE plan=%s AND (only_node IS NULL OR only_node=%s) AND (resume_node IS NULL OR resume_node=%s)
          AND memory_mib<=%s AND threads<=%s AND ordinal<>ALL(%s::int[]) AND
          (state='ready' OR (state='running' AND (node=%s OR %s) AND expires<=clock_timestamp()))
          ORDER BY resume_node IS NULL,only_node IS NULL,ordinal LIMIT 1 FOR UPDATE SKIP LOCKED""",
            (
                plan,
                node,
                node,
                cfg["budget_mib"],
                cfg["threads"],
                [x.ordinal for x in active],
                node,
                takeover,
            ),
        ).fetchone()
        if row is None:
            return None
        ordinal, memory, threads = row
        if (
            memory + sum(x.memory for x in active) > cfg["budget_mib"]
            or threads + sum(x.threads for x in active) > cfg["threads"]
        ):
            return None
        attempt = pg.execute(
            """UPDATE radio.harvest_job SET state='running',
          node=%s,resume_node=NULL,attempt=attempt+1,heartbeat=clock_timestamp(),
          expires=clock_timestamp()+%s*interval '1 second',error=NULL
          WHERE plan=%s AND ordinal=%s RETURNING attempt""",
            (node, cfg["lease_seconds"], plan, ordinal),
        ).fetchone()[0]
        return Lease(ordinal, attempt, memory, threads)


def heartbeat(pg, plan, cfg, active):
    """Renew the complete set at once. Only a newer owner or an explicit release fences a late renewal."""
    if not active:
        return set()
    return set(
        pg.execute(
            """UPDATE radio.harvest_job j SET heartbeat=clock_timestamp(),
        expires=clock_timestamp()+%s*interval '1 second'
        FROM unnest(%s::int[],%s::bigint[]) AS a(n,k)
        WHERE plan=%s AND j.ordinal=a.n AND j.attempt=a.k AND node=%s
        AND state='running' RETURNING ordinal,attempt""",
            (
                cfg["lease_seconds"],
                [x.ordinal for x in active],
                [x.attempt for x in active],
                plan,
                cfg["node"],
            ),
        )
    )


def finish(
    pg,
    plan,
    node,
    ordinal,
    attempt,
    *,
    digest=None,
    error=None,
    crash=False,
    stopped=False,
    fetched=0,
    published=0,
):
    """One winner, including when the client missed the commit acknowledgement."""
    state = "done" if digest else "error" if error else "ready"
    with pg.transaction():
        updated = pg.execute(
            """UPDATE radio.harvest_job SET
            state=CASE WHEN %s AND crashes>=2 THEN 'error' ELSE %s END,
            crashes=crashes+%s,resume_node=CASE WHEN %s THEN node END,
            fetched=%s,published=%s,accepted=CASE WHEN %s THEN clock_timestamp() END,
            digest=%s,artifact=%s,error=CASE WHEN %s AND crashes>=2 THEN 'WorkerExit' ELSE %s END,expires=NULL
            WHERE plan=%s AND ordinal=%s AND node=%s AND attempt=%s
            AND state='running'""",
            (
                crash,
                state,
                int(crash),
                stopped,
                fetched,
                published,
                bool(digest),
                digest,
                attempt if digest else None,
                crash,
                error,
                plan,
                ordinal,
                node,
                attempt,
            ),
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


def recover(pg, plan, node, ordinal, attempt, digest, **sizes):
    """The attempt stays valid through an outage unless ownership changed."""
    return finish(pg, plan, node, ordinal, attempt, digest=digest, **sizes)


def retry_publish(pg, plan, node, lease):
    """Count a killed publisher without invalidating the sealed attempt."""
    return bool(
        pg.execute(
            """UPDATE radio.harvest_job SET crashes=crashes+1 WHERE plan=%s AND ordinal=%s
           AND node=%s AND attempt=%s AND state='running' AND crashes<2""",
            (plan, lease.ordinal, node, lease.attempt),
        ).rowcount
    )


def release(pg, plan, node):
    """Fence a dead node without counting a crash."""
    return pg.execute(
        """UPDATE radio.harvest_job SET state='ready', expires=NULL,resume_node=NULL
        WHERE plan=%s AND node=%s AND (state='running' OR resume_node IS NOT NULL)""",
        (plan, node),
    ).rowcount


def reject(pg, plan, node, ordinal):
    """A replacement gets the same source identity. Its predecessor stays sealed."""
    if bool(ordinal) == bool(node):
        raise PlanError("choose either --ordinal or --node")
    return pg.execute(
        """UPDATE radio.harvest_job SET state='ready',node=NULL,digest=NULL,artifact=NULL,
            loaded=NULL,load_error=NULL,crashes=0 WHERE plan=%s AND state='done'
            AND legacy_id IS NULL AND (ordinal=%s OR node=%s)""",
        (plan, ordinal, node),
    ).rowcount


def hold(pg, plan, node, enabled):
    with pg.transaction():
        if not pg.execute(
            "SELECT 1 FROM radio.harvest_control WHERE plan=%s AND node='' FOR UPDATE", (plan,)
        ).fetchone():
            raise PlanError("unknown plan")
        pg.execute(
            """INSERT INTO radio.harvest_control(plan,node,mode,hold_load)
            VALUES(%s,%s,'resume',%s) ON CONFLICT(plan,node) DO UPDATE SET hold_load=excluded.hold_load""",
            (plan, node, enabled),
        )


def capacity(row, nodes):
    return any(
        (row.get("only_node") is None or row["only_node"] == name)
        and row["memory_mib"] <= limits["budget_mib"]
        and row.get("sensor_workers", 1) <= limits["threads"]
        for name, limits in nodes.items()
    )


def retry(pg, plan, ordinal, nodes, *, node=None, memory=None):
    with pg.transaction():
        row = pg.execute(
            """SELECT memory_mib,threads,only_node,error FROM radio.harvest_job
                        WHERE plan=%s AND ordinal=%s AND state='error' FOR UPDATE""",
            (plan, ordinal),
        ).fetchone()
        if not row or (row[2] and node and row[2] != node):
            raise PlanError("recording unavailable")
        if row[3] == "MemoryKill" and not node and (memory is None or memory <= row[0]):
            raise PlanError("raise the memory estimate or select a node")
        target = {
            "memory_mib": memory if memory is not None else row[0],
            "sensor_workers": row[1],
            "only_node": node or row[2],
        }
        if target["memory_mib"] <= 0 or not capacity(target, nodes):
            raise PlanError("no eligible node")
        pg.execute(
            """UPDATE radio.harvest_job SET state='ready',error=NULL,crashes=0,memory_mib=%s,only_node=%s
                    WHERE plan=%s AND ordinal=%s""",
            (target["memory_mib"], target["only_node"], plan, ordinal),
        )


def metrics(pg, plan, node):
    values = pg.execute(
        """SELECT coalesce(sum(seconds) FILTER (WHERE state='done' AND node=%s),0),
        sum(seconds),count(*) FILTER(WHERE node=%s AND (state='error' OR load_error IS NOT NULL)),
        coalesce(sum(crashes) FILTER(WHERE node=%s),0),
        count(*) FILTER(WHERE node=%s AND expires<=now()),
        coalesce(extract(epoch FROM now()-min(heartbeat) FILTER(WHERE node=%s AND state='running')),0),
        coalesce(sum(fetched) FILTER(WHERE node=%s),0),coalesce(sum(published) FILTER(WHERE node=%s),0),
        coalesce(extract(epoch FROM now()-min(accepted) FILTER(WHERE node=%s AND state='done' AND loaded IS NULL)),0)
        FROM radio.harvest_job WHERE plan=%s""",
        (node,) * 8 + (plan,),
    ).fetchone()
    return dict(
        zip(
            (
                "seconds_done",
                "seconds_total",
                "errors",
                "crashes",
                "expired",
                "heartbeat_age",
                "fetched",
                "published",
                "load_delay",
            ),
            map(float, values),
            strict=True,
        )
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
