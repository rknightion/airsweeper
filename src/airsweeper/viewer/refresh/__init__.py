"""Keep the summaries in step with the search copy, one recording at a time.

To add a summary, add one file to this folder with a function marked @step or @whole. The worker
finds it, runs it for everything that is loaded already, and then after each load.

A refresh only reads the search copy, in short transactions. It never takes the loaders' lock and
holds no lock that a load needs. A load may therefore commit in the middle of a refresh. The stamp
of the recording is then another one, and that refresh is thrown away and done again.
"""

from __future__ import annotations

import asyncio
import pkgutil
import sys
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import wraps
from graphlib import TopologicalSorter
from importlib import import_module
from typing import Any
from uuid import UUID
from weakref import WeakKeyDictionary

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from airsweeper.harvest.evidence import LOADER
from airsweeper.viewer import jobs, unknown, work_signals
from airsweeper.viewer.db import Database
from airsweeper.viewer.edits import store
from airsweeper.viewer.paging import stamp as written
from airsweeper.viewer.refresh import explained

_LOCK = 319000403
_SEARCH = 319000404
_SECONDS = 60  # for one statement of one recording
_BUDGET = 10  # then bring the steps over all recordings up to date
_PAUSE = 30  # between two runs of a step over all recordings, while loading goes on

Rebuild = Callable[[AsyncConnection, UUID], Awaitable[None]]
Whole = Callable[[AsyncConnection], Awaitable[None]]
_STEPS: dict[str, Rebuild] = {}
_WHOLE: dict[str, Whole] = {}
_DEPENDS: dict[str, tuple[str, ...]] = {}


def step(name: str, *, depends: tuple[str, ...] = ()) -> Callable[[Rebuild], Rebuild]:
    """Mark a function that replaces every row of one recording.

    It is also called for a recording that has gone, and must then only remove its rows. Every
    identity of the recording has its row in "identity" by then. Change the name when the rows get
    another meaning, so that all of them are made again. Name the other recording steps whose
    rows this one reads in depends. It waits for them and runs again when they rebuild.
    """

    def add(rebuild: Rebuild) -> Rebuild:
        _STEPS[name] = rebuild
        _DEPENDS[name] = depends
        return rebuild

    return add


def _graph() -> dict[str, list[str]]:
    """All prerequisites in execution order. A suspended step suspends its readers too."""
    graph: dict[str, list[str]] = {}
    for name in TopologicalSorter({key: _DEPENDS[key] for key in _STEPS}).static_order():
        if name not in _DEPENDS:
            raise ValueError(f"Unknown refresh dependency: {name}")
        parents = _DEPENDS[name]
        if name in _STEPS and all(parent in graph for parent in parents):
            graph[name] = sorted(set(parents).union(*(graph[parent] for parent in parents)))
    return graph


async def invalidate_readers(conn: AsyncConnection, name: str, recordings: list[UUID]) -> None:
    """Forget downstream stamps with the changed rows, retaining removal bookkeeping."""
    readers = [step for step, needs in _graph().items() if name in needs]
    if readers:
        await conn.execute(
            """UPDATE viewer_derived.loaded SET stamp=NULL,failed=NULL,retry=NULL
            WHERE recording=ANY(%s) AND step=ANY(%s) AND (stamp IS NOT NULL OR retry IS NOT NULL)""",
            (recordings, readers),
        )


def whole(name: str) -> Callable[[Whole], Whole]:
    """Mark a function that brings a small table over all recordings up to date in one statement."""

    def add(rebuild: Whole) -> Whole:
        _WHOLE[name] = rebuild
        return rebuild

    return add


def discover() -> None:
    for module in pkgutil.iter_modules(__path__):
        import_module(f"{__name__}.{module.name}")


async def existing(conn: AsyncConnection, *tables: str) -> set[str]:
    """Which of these tables there are. An older or plain search copy has fewer.

    One that is there but may not be read is an error later on, and not a count of nothing.
    """
    rows = await conn.execute(
        "SELECT name FROM unnest(%s::text[]) name WHERE to_regclass(name) IS NOT NULL",
        (list(tables),),
    )
    return {name async for (name,) in rows}


@asynccontextmanager
async def writing(db: Database) -> AsyncGenerator[AsyncConnection]:
    """One transaction of a refresh."""
    async with db.edit(_SECONDS) as conn:
        yield conn


async def ready(conn: AsyncConnection) -> bool:
    return bool(await existing(conn, "viewer_derived.loaded")) and await store.copy_there(conn)


async def _stamps(conn: AsyncConnection) -> str:
    """SQL for each recording and what identifies its present load.

    Every loader writes new rows in "batch" whenever it changes the items of a recording.
    """
    source = ""
    if await existing(conn, "radio.harvest_source"):
        # As JSON, because an older copy has no "loader" column.
        source = ",(SELECT to_jsonb(h)::text FROM radio.harvest_source h WHERE h.recording_id=r.id)"
    return f"""SELECT r.uid AS recording,r.start,md5(concat_ws('|',r.id,
        (SELECT string_agg(concat_ws(':',b.decoder_id,b.rows,extract(epoch FROM b.copied)),','
            ORDER BY b.decoder_id) FROM radio.batch b WHERE b.recording_id=r.id){source})) AS stamp
        FROM radio.recording r"""


async def _value(conn: AsyncConnection, query: str, values: Any = ()) -> Any:
    row = await (await conn.execute(query.encode(), values)).fetchone()
    return row[0] if row else None


async def _stamp(conn: AsyncConnection, recording: UUID) -> str | None:
    query = f"SELECT stamp FROM ({await _stamps(conn)}) s WHERE recording=%s"
    return await _value(conn, query, (recording,))


_COMBINED = "md5(coalesce(string_agg(stamp,'' ORDER BY recording),''))"


async def _all(conn: AsyncConnection) -> str:
    query = f"SELECT {_COMBINED} FROM ({await _stamps(conn)}) s"
    return await _value(conn, query)


async def alone(conn: AsyncConnection) -> bool:
    """Whether this transaction is the only one that refreshes. A second worker must wait."""
    return bool(await _value(conn, "SELECT pg_try_advisory_xact_lock(%s)", (_LOCK,)))


async def hold_search(conn: AsyncConnection) -> None:
    """Wait to be the only one that writes search rows, until this transaction ends.

    Edits have their own lock, so that they wait for one step of the search rows at most, and not
    for the other summaries of a large recording. PostgreSQL serves the waiting in order.
    """
    await conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SEARCH,))


class _Moved(Exception):
    """A load committed meanwhile. Ends the transaction, so that nothing mixed is stored."""


# Most recordings have no loaded clip. Leave the normal load stamp alone so a
# clip replacement only rebuilds unknown signals and the steps that read them.
_CLIP_STAMPS = f"""SELECT parent,md5(string_agg(child::text||stamp,'' ORDER BY child)) AS clips
    FROM ({explained.CLIPS}) links JOIN loads ON recording=child GROUP BY parent"""


async def _clip_stamp(conn: AsyncConnection, recording: UUID) -> str | None:
    query = f"""WITH loads AS NOT MATERIALIZED ({await _stamps(conn)})
        SELECT clips FROM ({_CLIP_STAMPS}) c WHERE parent=%s"""
    return await _value(conn, query, (recording,))


async def _due(conn: AsyncConnection) -> tuple[list[tuple[str, UUID, str | None]], str]:
    """Removed files first, then newest loads. Order steps before cutting the batch.

    Keep the combined stamp even when nothing is due. A changed snapshot needs
    just one pass over the loader's tables to establish that nothing is due.
    """
    graph = _graph()
    signals = work_signals.work
    columns, totals = "0,0", ""
    if signals.metrics:
        # Use the scheduler's eligibility before limiting the batch to 100 steps.
        columns = "n.ready,n.delayed"
        totals = """CROSS JOIN (SELECT count(DISTINCT recording) FILTER (WHERE runnable) AS ready,
            count(DISTINCT recording) FILTER (WHERE NOT runnable) AS delayed FROM eligible) n"""
    rows = await (
        await conn.execute(
            f"""WITH loads AS MATERIALIZED ({await _stamps(conn)}), pending AS (
                SELECT l.step,l.recording,NULL::text AS stamp,NULL::timestamptz AS start,
                    l.retry>now() AS deferred
                FROM viewer_derived.loaded l
                WHERE NOT EXISTS(SELECT FROM radio.recording r WHERE r.uid=l.recording)
                    AND l.step=ANY(%(steps)s)
                UNION ALL SELECT x.step,s.recording,s.stamp,s.start,l.failed=s.stamp AND l.retry>now()
                FROM loads s
                CROSS JOIN unnest(%(steps)s::text[]) x(step)
                LEFT JOIN viewer_derived.loaded l ON l.step=x.step AND l.recording=s.recording
                LEFT JOIN ({_CLIP_STAMPS}) c ON c.parent=s.recording AND x.step='{unknown.STEP}'
                WHERE l.stamp IS DISTINCT FROM s.stamp OR l.clips IS DISTINCT FROM c.clips
                    OR l.failed=s.stamp), delayed AS (
                SELECT recording,array_agg(step) AS steps FROM pending WHERE deferred GROUP BY recording
            ), eligible AS (
                SELECT p.*, p.deferred IS NOT TRUE AND
                    ((%(graph)s::jsonb->p.step) ?| d.steps) IS NOT TRUE AS runnable
                FROM pending p LEFT JOIN delayed d USING(recording))
            SELECT step,recording,stamp,combined,{columns}
            FROM (SELECT {_COMBINED} AS combined FROM loads) summary {totals}
            LEFT JOIN (SELECT * FROM eligible WHERE runnable) due ON true
            ORDER BY start DESC NULLS FIRST,recording,array_position(%(steps)s::text[],step) LIMIT 100""".encode(),
            {"steps": list(graph), "graph": Jsonb(graph)},
        )
    ).fetchall()
    _, _, _, combined, waiting, aside = rows[0]
    signals.aside = aside
    signals.gauge("refresh.due", waiting)
    signals.gauge("refresh.set_aside", aside)
    return [(step, rec, stamp) for step, rec, stamp, *_ in rows if step is not None], combined


async def _one(db: Database, name: str, recording: UUID, before: str | None) -> bool:
    """Commit a step with its stamp only if the load still matches the start of the batch."""
    async with writing(db) as conn:
        if not await alone(conn):
            return False
        # A prerequisite may have failed or moved since this batch was picked. On removal
        # a prerequisite has finished when its tracking row has gone.
        needs = _graph()[name]
        if needs:
            rows = await conn.execute(
                """SELECT nullif(stamp,failed) FROM viewer_derived.loaded
                WHERE recording=%s AND step=ANY(%s)""",
                (recording, needs),
            )
            stamps = [stamp async for (stamp,) in rows]
            expected = [] if before is None else [before] * len(needs)
            if stamps != expected:
                raise _Moved
        clips = await _clip_stamp(conn, recording) if name == unknown.STEP else None
        await _STEPS[name](conn, recording)
        if name == unknown.STEP and await _clip_stamp(conn, recording) != clips:
            raise _Moved
        if await _stamp(conn, recording) != before:
            raise _Moved
        if before is None:
            await conn.execute(
                "DELETE FROM viewer_derived.loaded WHERE step=%s AND recording=%s",
                (name, recording),
            )
        else:
            await conn.execute(
                """INSERT INTO viewer_derived.loaded(step,recording,stamp,clips) VALUES(%s,%s,%s,%s)
                ON CONFLICT(step,recording) DO UPDATE
                SET stamp=excluded.stamp,clips=excluded.clips,at=now(),failed=NULL,retry=NULL""",
                (name, recording, before, clips),
            )
            await invalidate_readers(conn, name, [recording])
    return True


async def _failed(
    db: Database, name: str, recording: UUID, tried: str | None, error: Exception
) -> None:
    """Put one bad load of a recording aside for a while, so that it cannot hold up the others.

    "tried" is the load that failed. Another one may be there by now, and that one is due.
    """
    # Only the kind of error: its text can hold values.
    print(f"viewer refresh: {name} failed ({type(error).__name__})", file=sys.stderr, flush=True)
    async with db.edit() as conn:
        await conn.execute(
            """INSERT INTO viewer_derived.loaded(step,recording,failed,retry)
            VALUES(%(step)s,%(recording)s,%(stamp)s,now()+interval '10 minutes')
            ON CONFLICT(step,recording) DO UPDATE SET failed=excluded.failed,retry=excluded.retry""",
            {"step": name, "recording": recording, "stamp": tried},
        )
        if tried is not None:
            await invalidate_readers(conn, name, [recording])


async def _over_all(db: Database, before: str, *, quiet: bool) -> bool:
    complete = True
    for name, rebuild in _WHOLE.items():
        began = None
        outcome = "failed"
        try:
            async with writing(db) as conn:
                if not await alone(conn):
                    return False
                due = await _value(
                    conn,
                    """SELECT stamp IS DISTINCT FROM %s AND (%s OR at<now()-%s*interval '1 second')
                    FROM viewer_derived.refreshed WHERE step=%s""",
                    (before, quiet, _PAUSE, name),
                )
                if due is False:
                    continue
                began = time.monotonic()
                await rebuild(conn)
                matched = await _all(conn) == before
                if matched:
                    await conn.execute(
                        """INSERT INTO viewer_derived.refreshed(step,stamp,at) VALUES(%s,%s,now())
                        ON CONFLICT(step) DO UPDATE SET stamp=excluded.stamp,at=excluded.at""",
                        (name, before),
                    )
            complete = complete and matched
            outcome = "ok" if matched else "moved"
        finally:
            if began is not None:
                work_signals.work.refresh_step(name, began, outcome)
    return complete


async def _snapshot(conn: AsyncConnection) -> tuple:
    """A conservative change detector, not a durable cursor.

    Compare the full visibility boundary, including transactions still open. A loader
    committing out of order changes it too. Take it *before* each check, so a concurrent
    commit (including our own writes) always buys another pass. Unrelated writes can
    also cost a pass. Never reuse across pools, server restarts or database replacements.
    """
    row = await (
        await conn.execute("""SELECT pg_current_snapshot()::text,
        pg_postmaster_start_time(),oid FROM pg_database WHERE datname=current_database()""")
    ).fetchone()
    assert row
    return row


def on_change(work: jobs.Tick) -> jobs.Tick:
    """Skip a completed comparison only if all its inputs depend on database rows alone."""
    seen: WeakKeyDictionary[Database, tuple] = WeakKeyDictionary()

    @wraps(work)
    async def check(db: Database) -> None:
        async with writing(db) as conn:
            before = await _snapshot(conn)
        if seen.get(db) != before:
            await work(db)
            seen[db] = before

    return check


_caught_up: WeakKeyDictionary[Database, tuple] = WeakKeyDictionary()


async def refresh(db: Database, seconds: float = _BUDGET) -> bool:
    """Catch up with the search copy for about so long. Return whether everything was read."""
    discover()
    end = time.monotonic() + seconds
    while True:
        async with writing(db) as conn:
            if not await ready(conn):
                return False
            snapshot = (await _snapshot(conn), _graph(), tuple(_WHOLE))
            if _caught_up.get(db) == snapshot:
                return True
            # A direct refresh may run before the worker's first tick. Consume the
            # revisions before building rows, or the worker will invalidate those
            # same rows again. Never acknowledge a revision after doing the work.
            if not await alone(conn):
                return False
            if await _recordings(conn) == _BATCH:
                if time.monotonic() >= end:
                    return False
                continue
            begun = await _value(conn, "SELECT now()")
            due, combined = await _due(conn)
            if not due or time.monotonic() >= end:
                break
            await _know(conn)
        for name, recording, before in due:
            if time.monotonic() >= end:
                break
            started = time.monotonic()
            outcome = "failed"
            try:
                committed = await _one(db, name, recording, before)
                outcome = "ok" if committed else "contended"
                if not committed:
                    return False
            except _Moved:
                outcome = "moved"
            except Exception as error:  # noqa: BLE001 - one bad recording must not stop the others
                await _failed(db, name, recording, before, error)
            finally:
                work_signals.work.refresh_step(name, started, outcome)
    finished = await _over_all(db, combined, quiet=not due)
    if due:
        return False
    cacheable = False
    async with db.edit() as conn:
        if await alone(conn):
            await _note(conn, begun, combined)
            # A retry can become due without anyone writing to the database.
            cacheable = finished and not await _value(
                conn, "SELECT EXISTS(SELECT FROM viewer_derived.loaded WHERE retry IS NOT NULL)"
            )
    if cacheable:
        _caught_up[db] = snapshot
        if not work_signals.work.aside:
            work_signals.work.completed = time.monotonic()
    return True


async def _note(conn: AsyncConnection, at: Any, combined: str) -> None:
    """Record a new load set or a rebuild of the same load, never a heartbeat.

    Whole steps record their own match when they rebuild. For recording steps the
    combined stamp also catches the last removal, when no loaded row remains.
    """
    graph = _graph()
    await conn.execute(
        """INSERT INTO viewer_derived.refreshed(step,stamp,at)
        SELECT given.step,%(stamp)s,%(at)s FROM unnest(%(steps)s::text[]) given(step)
        LEFT JOIN viewer_derived.refreshed old USING(step)
        WHERE (old.stamp IS DISTINCT FROM %(stamp)s OR EXISTS(
            SELECT FROM viewer_derived.loaded l WHERE l.step=given.step AND l.at>old.at))
        AND NOT EXISTS(SELECT FROM viewer_derived.loaded l WHERE (l.failed IS NOT NULL OR l.retry>now())
            AND (l.step=given.step OR (%(graph)s::jsonb->given.step) ? l.step))
        ON CONFLICT(step) DO UPDATE SET stamp=excluded.stamp,at=excluded.at""",
        {"steps": list(graph), "graph": Jsonb(graph), "at": at, "stamp": combined},
    )


_running: dict[str, asyncio.Task[Any]] = {}


def beside(name: str, work: Callable[[Database], Awaitable[Any]], db: Database) -> None:
    """Start work that the other regular checks must not wait for, unless it still runs."""

    async def run() -> None:
        with work_signals.work.tick(name):
            await work(db)

    before = _running.get(name)
    if before and not before.done():
        return
    _running[name] = asyncio.create_task(run())
    if before:
        before.result()  # the worker reports what went wrong


_quiet: WeakKeyDictionary[Database, UUID] = WeakKeyDictionary()
_BATCH = 1000


async def _recordings(conn: AsyncConnection) -> int:
    """Commit recording revisions and their invalidations together under the refresh lock."""
    changed = await conn.execute(
        """WITH pending AS MATERIALIZED (
            SELECT d.*,d.calls IS DISTINCT FROM s.calls AS rebuild,d.words IS DISTINCT FROM s.words AS reindex
            FROM radio.dirty_recording d LEFT JOIN viewer_derived.recording_seen s USING(recording)
            WHERE d.revision IS DISTINCT FROM s.revision ORDER BY d.recording LIMIT %s),
            reset AS (UPDATE viewer_derived.loaded l SET stamp=NULL,failed=NULL,retry=NULL
                FROM pending p WHERE l.recording=p.recording AND (p.rebuild OR p.reindex AND l.step='search'))
            INSERT INTO viewer_derived.recording_seen(recording,revision,words,calls)
            SELECT recording,revision,words,calls FROM pending
            ON CONFLICT(recording) DO UPDATE SET revision=excluded.revision,words=excluded.words,calls=excluded.calls""",
        (_BATCH,),
    )
    if changed.rowcount:
        # A new recording has no loaded rows to wake another worker. If this
        # refresh stops here, its acknowledgement must not leave that worker idle.
        await conn.execute("UPDATE viewer_derived.refresh_clock SET revision=gen_random_uuid()")
    return changed.rowcount


async def _drain(db: Database) -> None:
    """Acknowledge only the revisions whose invalidation commits with this transaction.

    A later commit leaves another mismatch. A crash after acknowledgement still
    leaves the pending work in loaded, including the downstream dependency chain.
    """
    async with writing(db) as conn:
        if not await ready(conn) or not await alone(conn):
            return
        await conn.execute("""WITH seen AS (
            INSERT INTO viewer_derived.day_seen_revision SELECT d.* FROM radio.dirty_day d
            LEFT JOIN viewer_derived.day_seen_revision s USING(day) WHERE s.revision IS DISTINCT FROM d.revision
            ON CONFLICT(day) DO UPDATE SET revision=excluded.revision RETURNING day)
            -- Lock even a queued page. Its publisher may be clearing the old
            -- request in an uncommitted transaction. Keep any existing retry.
            UPDATE viewer_derived.day_page SET due=coalesce(due,now()) WHERE day IN (TABLE seen)""")
        await conn.execute("""WITH changed AS (
            UPDATE viewer_derived.refresh_clock s SET models=m.revision FROM radio.model_change m
            WHERE s.models IS DISTINCT FROM m.revision RETURNING true)
            UPDATE viewer_derived.loaded SET stamp=NULL WHERE step='text-coverage'
            AND EXISTS(TABLE changed)""")
        changed = await _recordings(conn)
        clock = await _value(conn, "SELECT revision FROM viewer_derived.refresh_clock")
        if not changed and _quiet.get(db) == clock:
            # The worker verified a quiet copy without writing a heartbeat.
            work_signals.work.completed = time.monotonic()
            return
        _quiet.pop(db, None)
        _caught_up.pop(db, None)
    if await refresh(db) and db in _caught_up:
        _quiet[db] = clock


@jobs.every(1)
async def _tick(db: Database) -> None:
    beside("recordings", _drain, db)


async def _arriving(conn: AsyncConnection) -> bool:
    """Whether a shared harvest still has recordings to load, or to load again for a new release."""
    there = await existing(conn, "radio.harvest_job", "radio.harvest_source", "radio.harvest_move")
    parts = ["false"]
    if "radio.harvest_job" in there:
        # After a release move the queue that lost has jobs that nobody will load. The first move
        # makes this table, so the right to read it can be missing. Those jobs then still count.
        lost = ""
        if "radio.harvest_move" in there and await _value(
            conn, "SELECT has_table_privilege('radio.harvest_move','SELECT')"
        ):
            lost = """AND NOT EXISTS(SELECT FROM radio.harvest_move m
                WHERE m.phase='accepted' AND m.previous=j.plan OR m.phase='reverted' AND m.plan=j.plan)"""
        parts.append(f"""EXISTS(SELECT FROM radio.harvest_job j
            WHERE (j.state IN ('kept','ready','running') OR j.state='done' AND j.loaded IS NULL) {lost})""")
    if "radio.harvest_source" in there:
        parts.append(f"""EXISTS(SELECT FROM radio.harvest_source h
            WHERE coalesce((to_jsonb(h)->>'loader')::int,1)<{LOADER})""")
    return await _value(conn, f"SELECT {' OR '.join(parts)}")


async def status(conn: AsyncConnection, name: str = "") -> dict[str, Any]:
    """What each summary reply says about its age.

    "refreshed" is when the summary last matched the search copy. "loading" is true while
    recordings wait to be loaded or while this summary has not read all that are loaded. Without a
    name, it describes the loader's own counts, which change together with the items.
    """
    discover()
    behind = 0
    at = await _value(conn, "SELECT now()")
    if name in _WHOLE:
        behind = await _value(
            conn,
            """SELECT count(*) FROM (VALUES(1)) one WHERE NOT EXISTS(
                SELECT FROM viewer_derived.refreshed WHERE step=%s AND stamp=%s)""",
            (name, await _all(conn)),
        )
    elif name == unknown.STEP:
        behind = await _value(
            conn,
            f"""WITH loads AS MATERIALIZED ({await _stamps(conn)})
            SELECT count(*) FROM loads s LEFT JOIN ({_CLIP_STAMPS}) c ON c.parent=s.recording
            FULL JOIN (SELECT * FROM viewer_derived.loaded WHERE step=%s) l ON l.recording=s.recording
            WHERE (l.stamp,l.clips) IS DISTINCT FROM (s.stamp,c.clips)""",
            (name,),
        )
    elif name:
        behind = await _value(
            conn,
            f"""SELECT count(*) FROM ({await _stamps(conn)}) s
            FULL JOIN (SELECT * FROM viewer_derived.loaded WHERE step=%s) l USING(recording)
            WHERE l.stamp IS DISTINCT FROM s.stamp""",
            (name,),
        )
    if behind:
        at = await _value(conn, "SELECT at FROM viewer_derived.refreshed WHERE step=%s", (name,))
    return {
        "refreshed": written(at) if at else None,
        "loading": bool(behind) or await _arriving(conn),
    }


async def _know(conn: AsyncConnection) -> None:
    """Number new identities once per batch, directly from the loader's dictionary.

    Read after taking the stamps and commit before running the steps. A new load is
    detected by _one and an edit naming an identity need never wait for a long step.
    """
    await conn.execute(
        """INSERT INTO viewer_derived.identity(scheme,value,network)
        SELECT p.scheme,p.value,p.network FROM radio.party p
        WHERE NOT EXISTS(SELECT FROM viewer_derived.identity i
            WHERE i.scheme=p.scheme AND i.value=p.value AND i.network=p.network)
        ORDER BY 1,2,3 ON CONFLICT DO NOTHING"""
    )
    await conn.execute(
        """INSERT INTO viewer_derived.identity(scheme,value,network)
        SELECT DISTINCT p.scheme,p.value,'' FROM radio.party p
        WHERE NOT EXISTS(SELECT FROM viewer_derived.identity i
            WHERE i.scheme=p.scheme AND i.value=p.value AND i.network='')
        ORDER BY 1,2 ON CONFLICT DO NOTHING"""
    )
