"""One durable writer. Replace only the completed cuts in a single transaction."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path

from airsweeper import listen_store
from airsweeper.sigmf import Meta, read_meta

from . import checkpoint
from .decode import SENSOR, Errors, Request, Results, Work, build

SCHEMA = """
pragma journal_mode=WAL;
pragma foreign_keys=on;
create table if not exists indexed_input(path text primary key, stamp text) without rowid;
create table if not exists metadata_only(
 path text,hz integer,width integer,first integer,stop integer,
 primary key(path,hz,width,first,stop)
) without rowid;
create table if not exists work(
 path text, hz integer, width integer, decoder text, version integer, settings text,
 state text, attempts integer, reason text, primary key(path,hz,width,decoder)
) without rowid;
create table if not exists result(
 path text, hz integer, width integer, decoder text, minute integer,
 state text, sampled integer, visits integer, peak_db real, certainty text, protocol text,
 checked_words integer, frames integer,
 primary key(path,hz,width,decoder,minute),
 foreign key(path,hz,width,decoder) references work(path,hz,width,decoder)
) without rowid;
create table if not exists intervals(
 path text,hz integer,width integer,sample_offset integer,meta text,cut text,
 primary key(path,hz,width,sample_offset)
) without rowid;
create table if not exists replays(
 path text,hz integer,width integer,decoder text,version integer,source text,
 primary key(path,hz,width,decoder)
) without rowid;
create table if not exists interval_work(
 path text,hz integer,width integer,first integer,stop integer,decoder text,version integer,build text,digest text,state text,
 primary key(path,hz,width,first,decoder,version,build)
) without rowid;
create table if not exists replay_times(decoder text,build text,seconds real,wall real);
create table if not exists amateur_rejections(
 path text,hz integer,width integer,decoder text,minute integer,from_cache integer,
 reason text,refusal text,attempts integer,
 primary key(path,hz,width,decoder,minute,from_cache,refusal)
) without rowid;
create table if not exists packet_checks(
 path text,hz integer,width integer,decoder text,minute integer,from_cache integer,
 passed integer,failed integer,frames integer,
 primary key(path,hz,width,decoder,minute,from_cache)
) without rowid;
create view if not exists harvest as
 select r.*,w.version,w.settings from result r join work w using(path,hz,width,decoder)
 where w.state='done';
"""


FORMAT = """
create table if not exists harvest_format(version integer primary key);
insert or ignore into harvest_format values(1);
create index if not exists harvest_message_build on messages(decoder,version);
create index if not exists harvest_call_build on calls(decoder,json_extract(fields,'$.decoder_version'));
create index if not exists harvest_signal_build on observations(json_extract(fields,'$.decoder'),json_extract(fields,'$.decoder_version'));
"""


_prior: ContextVar[tuple] = ContextVar("harvest_prior", default=())


def compatible(path: Path, readers: set[str], history=(), *, previous_only=False) -> None:
    """Inspect before the shared writer can migrate a file or record a run."""
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        if (
            db.execute("pragma user_version").fetchone()[0] != 2
            or not db.execute(
                "select 1 from sqlite_schema where type='table' and name='harvest_format'"
            ).fetchone()
            or db.execute("select version from harvest_format").fetchall() != [(1,)]
        ):
            raise ValueError("use a new harvest database for this schema")
        for name in readers:
            accepted = {item["builds"][name] for item in history if name in item["builds"]}
            if not previous_only:
                accepted.add(build(name))
            for table, decoder, column in (
                ("messages", "decoder", "version"),
                ("calls", "decoder", "json_extract(fields,'$.decoder_version')"),
                (
                    "observations",
                    "json_extract(fields,'$.decoder')",
                    "json_extract(fields,'$.decoder_version')",
                ),
                ("work", "decoder", "json_extract(settings,'$.build')"),
            ):
                where = " and ".join(f"{column} is not ?" for _ in accepted)
                done = " and state='done'" if table == "work" else ""
                query = f"select 1 from {table} where {decoder}=?{done} and {where} limit 1"
                if (
                    not accepted
                    or None in accepted
                    or db.execute(query, (name, *accepted)).fetchone()
                ):
                    raise ValueError(
                        "different reader build in this database, use backfill or a fresh folder"
                    )


@contextmanager
def connect(
    folder: Path, settings: dict, readers: set[str] | None = None
) -> Generator[tuple[sqlite3.Connection, int]]:
    import fcntl

    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = folder / "harvest.db"
    with (folder / "harvest.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        history = ()
        pin = os.environ.get("AIRSWEEPER_HARVEST_PIN")
        if pin and "backfill" not in settings:
            from .progress import read

            launch = read(folder / "launch.json")
            history = tuple(launch.get("history", ()))
            if not history or launch.get("sha256") != pin:
                raise ValueError("missing approved harvest release")
        if "backfill" not in settings and path.exists() and path.stat().st_size:
            compatible(path, readers or set(), history)
        with listen_store.run(path, settings, program="harvest") as (db, ident):
            db.executescript(SCHEMA)
            if "backfill" not in settings:
                db.executescript(FORMAT)
            if history:
                with db:
                    db.execute(
                        "create table if not exists harvest_releases(run integer primary key references runs(id),pin text not null)"
                    )
                    for release in history:
                        db.execute(
                            "insert or ignore into harvest_releases select id,? from runs where id<=? and program='harvest'",
                            (release["pin"], release["through"]),
                        )
                    db.execute("insert into harvest_releases values(?,?)", (ident, pin))
            with _prior.set(history):
                yield db, ident


def restrictions(db: sqlite3.Connection, path: Path) -> tuple[tuple[int, int, int, int], ...]:
    return tuple(
        tuple(row)
        for row in db.execute(
            "select hz,width,first,stop from metadata_only where path=?", (str(path),)
        )
    )


def input_stamp(path: Path, meta: Meta) -> str:
    info = (path.parent / meta.file).stat()
    return json.dumps(
        [
            [meta.start, meta.radio, meta.centre_hz, meta.rate_hz],
            meta.file,
            info.st_size,
            info.st_mtime_ns,
            path.stat().st_mtime_ns,
        ]
    )


def cached(
    db: sqlite3.Connection, path: Path, requests: tuple[Request, ...], folder: Path, repeat: bool
) -> Work | None:
    todo = []
    cuts = {}
    meta = None
    for request in requests:
        identity = key(path, request)
        records = db.execute(
            "select meta,cut from intervals where path=? and hz=? and width=? and coalesce(json_extract(cut,'$.index_only'),0)=0 order by sample_offset",
            identity[:3],
        ).fetchall()
        if not records:
            continue
        prior = db.execute(
            "select version,source from replays where path=? and hz=? and width=? and decoder=?",
            identity,
        ).fetchone()
        items = [json.loads(r["cut"]) for r in records]
        if (
            not repeat
            and prior
            and tuple(prior)
            == (request.version, fingerprint(items, request.decoder, request.reason))
        ):
            continue
        for record, item in zip(records, items, strict=True):
            if meta is not None and record["meta"] != meta:
                raise ValueError("inconsistent retained metadata")
            meta = record["meta"]
            cuts[request.tuning, item["start"]] = item
        todo.append(request)
    if meta is None:
        return None
    if len({item.get("checksum") for item in cuts.values()}) > 1:
        raise ValueError("mismatched cached recordings")
    return Work(
        path,
        Meta(**json.loads(meta)),
        tuple(todo),
        0,
        False,
        folder,
        True,
        tuple(cuts.values()),
        protected=restrictions(db, path),
    )


def fingerprint(cuts: list[dict], name: str, reason: str | None = None) -> str:
    import hashlib

    fields = [build(name), cuts]
    if reason:
        fields.append(reason)
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def key(path: Path, request: Request) -> tuple[str, int, int, str]:
    return (str(path), request.tuning.centre, request.tuning.width, request.decoder)


def claim(
    db: sqlite3.Connection,
    path: Path,
    requests: tuple[Request, ...],
    audit: int,
    gated: bool,
    repeat: bool,
    folder: Path,
    retain: bool,
    from_cache: bool,
    cache_types: tuple[str, ...] = (),
    cache_limit: int = 0,
    gate_sensors: bool = False,
    *,
    meta: Meta | None = None,
) -> Work | None:
    if from_cache:
        return cached(db, path, requests, folder, repeat)
    meta = meta or read_meta(path, sequential=True)
    data = path.parent / meta.file
    info = data.stat()
    source = {
        "cache_types": cache_types,
        "cache_limit": cache_limit,
        "audit": audit,
        "retain": retain,
        "gated": gated,
        "size": info.st_size,
        "mtime": info.st_mtime_ns,
        "metadata": path.stat().st_mtime_ns,
        "started": meta.start,
        "rate": meta.rate_hz,
    }
    identity_fields = [meta.start, meta.radio, meta.centre_hz, meta.rate_hz]
    stamp = input_stamp(path, meta)
    current = db.execute("select stamp from indexed_input where path=?", (str(path),)).fetchone()
    replaced = current is not None and current[0] != stamp
    protected = (
        []
        if current and json.loads(current[0])[0] != identity_fields
        else list(restrictions(db, path))
    )
    if not current:
        # Older databases already have the completed classification by minute.
        from .events import METADATA

        minute_samples = meta.rate_hz * 60
        for hz, width, minute, protocol in db.execute(
            "select hz,width,minute,protocol from result where path=?", (str(path),)
        ):
            if protocol in METADATA:
                protected.append(
                    (hz, width, minute * minute_samples, (minute + 1) * minute_samples)
                )
    history = _prior.get()
    preserve = (
        history
        and not repeat
        and current
        and not replaced
        and not db.execute(
            "select 1 from work where path=? and state!='done' limit 1", (str(path),)
        ).fetchone()
    )
    todo = []
    with db:
        for request in requests:
            if not request.tuning.covered(meta):
                continue
            identity = key(path, request)
            settings = json.dumps(
                {
                    **source,
                    **(
                        {"gate_sensors": True} if gate_sensors and request.decoder == SENSOR else {}
                    ),
                    "build": build(request.decoder),
                    **({"admission_reason": request.reason} if request.reason else {}),
                }
            )
            prior = db.execute(
                "select version,settings,state from work where path=? and hz=? and width=? and decoder=?",
                identity,
            ).fetchone()
            if not repeat and prior and tuple(prior) == (request.version, settings, "done"):
                continue
            if preserve and prior and prior[2] == "done":
                before = json.loads(prior[1])
                after = json.loads(settings)
                old = before.pop("build", None)
                after.pop("build")
                for config in (before, after):
                    config.pop("gate_sensors", None)
                if before == after and any(
                    item["builds"].get(request.decoder) == old for item in history
                ):
                    continue
            db.execute(
                """insert into work values(?,?,?,?,?,?,'running',1,null)
            on conflict(path,hz,width,decoder) do update set version=excluded.version,
            settings=excluded.settings,state='running',attempts=attempts+1,reason=null""",
                (*identity, request.version, settings),
            )
            todo.append(request)
    return (
        Work(
            path,
            meta,
            tuple(todo),
            audit,
            gated,
            folder,
            retain,
            stamp=stamp,
            gate_sensors=gate_sensors,
            replaced=replaced,
            protected=tuple(protected),
            cache_types=cache_types,
            cache_limit=cache_limit,
        )
        if todo
        else None
    )


def ranges(cuts: list[dict], rate: int) -> list[tuple[int, int]]:
    """Replace overlapping saved windows once and leave unsearched gaps alone."""
    return _merged([(round(c["start"] * rate), round(c["stop"] * rate)) for c in cuts])


def _merged(bounds: list[tuple[int, int]]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for start, stop in sorted(bounds):
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(stop, spans[-1][1]))
        else:
            spans.append((start, stop))
    return spans


def finish(
    db: sqlite3.Connection,
    run_id: int,
    work: Work,
    rows: Results,
    errors: Errors,
    duration: float,
    checksum: str | None,
) -> None:
    m = work.meta
    recording = {
        "path": str(work.path.parent / m.file),
        "checksum": checksum,
        "hz": m.centre_hz,
        "fs": m.rate_hz,
        "radio": m.radio,
        "start": m.start,
        "seconds": m.seconds or (None if work.saved else duration),
    }
    # An unindexed stream supplies its sample count only at EOF. Persist
    # that count to give offline replay the same whole-recording identity.
    metadata = json.dumps({**asdict(m), "samples": m.samples or round(duration * m.rate_hz)})
    with db:
        path = str(work.path)
        if not work.saved and rows:
            # All readers share the interval index. Invalidate the old generation
            # once, before any successful request writes its replacement.
            legacy = db.execute(
                "select json_extract(cut,'$.checksum') from intervals where path=? limit 1", (path,)
            ).fetchone()
            if work.replaced or (legacy and checksum and legacy[0] != checksum):
                for table in (
                    "intervals",
                    "interval_work",
                    "replays",
                    "packet_checks",
                    "amateur_rejections",
                    "metadata_only",
                ):
                    db.execute(f"delete from {table} where path=?", (path,))
            db.execute("insert or replace into indexed_input values(?,?)", (path, work.stamp))
        restrictions = {
            (r.tuning.centre, r.tuning.width, first, stop)
            for (r, _), result in rows.items()
            for first, stop in result.restrictions
        }
        if not work.saved:
            restrictions.update(work.protected)
        db.executemany(
            "insert or ignore into metadata_only values(?,?,?,?,?)",
            [(path, *v) for v in restrictions],
        )
        for request in work.requests:
            identity = key(work.path, request)
            error = errors.get(request)
            if not error and request.reason:
                if not work.saved:
                    db.execute(
                        "delete from amateur_rejections where path=? and hz=? and width=? and decoder=?",
                        identity,
                    )
                for (r, minute), value in rows.items():
                    if r != request:
                        continue
                    if work.saved:
                        db.execute(
                            "delete from amateur_rejections where path=? and hz=? and width=? and decoder=? and minute=? and from_cache=1",
                            (*identity, minute),
                        )
                    db.executemany(
                        "insert into amateur_rejections values(?,?,?,?,?,?,?,?,?)",
                        [
                            (*identity, minute, bool(work.saved), request.reason, why, count)
                            for why, count in value.rejections.items()
                        ],
                    )
            if not error and work.retain:
                events = [
                    event
                    for (r, _), value in rows.items()
                    if r == request
                    for event in value.output
                ]
                cuts = [c for c in work.saved if (c["hz"], c["width"]) == identity[1:3]]
                bounds = ranges(cuts, m.rate_hz) if work.saved else [(0, 2**63 - 1)]
                if request.reason:
                    # A policy refusal says nothing about a previous accepted read.
                    bounds = _merged(
                        [
                            (a, b)
                            for (r, _), v in rows.items()
                            if r == request
                            for a, b, _, state in v.attempts
                            if state in {"found", "empty"}
                        ]
                    )
                written = 0
                for start, stop in bounds:
                    selected = [
                        event for event in events if start <= event[1]["sample_offset"] < stop
                    ]
                    written += listen_store.replace(
                        db,
                        run_id,
                        work.folder / "audio",
                        selected,
                        recording,
                        frequency_hz=identity[1],
                        decoder=request.decoder,
                        generation=request.version,
                        first=start,
                        stop=stop,
                    )
                if written != len(events):
                    raise ValueError("event outside recording")
                for (r, _), value in rows.items():
                    if r != request:
                        continue
                    db.executemany(
                        "delete from interval_work where path=? and hz=? and width=? and first=? and decoder=?",
                        [(*identity[:3], first, request.decoder) for first, *_ in value.attempts],
                    )
                    db.executemany(
                        "insert or replace into interval_work values(?,?,?,?,?,?,?,?,?,?)",
                        [
                            (
                                *identity[:3],
                                first,
                                stop,
                                request.decoder,
                                request.version,
                                build(request.decoder),
                                digest,
                                state,
                            )
                            for first, stop, digest, state in value.attempts
                        ],
                    )
                if work.saved:
                    db.execute(
                        "insert or replace into replays values(?,?,?,?,?,?)",
                        (
                            *identity,
                            request.version,
                            fingerprint(cuts, request.decoder, request.reason),
                        ),
                    )
                else:
                    for (r, _), value in rows.items():
                        if r == request:
                            db.executemany(
                                """insert into intervals values(?,?,?,?,?,?)
                                on conflict do update set meta=excluded.meta,cut=excluded.cut
                                where coalesce(json_extract(intervals.cut,'$.index_only'),0)
                                   or not coalesce(json_extract(excluded.cut,'$.index_only'),0)""",
                                [
                                    (
                                        *identity[:3],
                                        round(c["start"] * m.rate_hz),
                                        metadata,
                                        json.dumps({**c, "checksum": checksum}),
                                    )
                                    for c in value.cuts
                                ],
                            )
            if not error and request.decoder.startswith("packet-"):
                if not work.saved:
                    db.execute(
                        "delete from packet_checks where path=? and hz=? and width=? and decoder=? and from_cache=0",
                        identity,
                    )
                db.executemany(
                    "insert or replace into packet_checks values(?,?,?,?,?,?,?,?,?)",
                    [
                        (
                            *identity,
                            minute,
                            bool(work.saved),
                            value.checked_words,
                            value.failures,
                            value.frames,
                        )
                        for (r, minute), value in rows.items()
                        if r == request and value.failures is not None
                    ],
                )
            if work.saved:
                continue
            if not error:
                db.execute(
                    "delete from result where path=? and hz=? and width=? and decoder=?", identity
                )
            db.execute(
                """update work set state=?,reason=? where path=? and hz=? and width=? and decoder=?""",
                ("error" if error else "done", error, *identity),
            )
        if rows and not work.saved:
            db.executemany(
                "insert into result values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        *key(work.path, r),
                        minute,
                        v.state,
                        v.sampled,
                        v.visits,
                        v.peak_db,
                        v.certainty.name.lower(),
                        v.protocol,
                        v.checked_words,
                        v.frames,
                    )
                    for (r, minute), v in rows.items()
                ],
            )

        # A classification can arrive after another reader indexed the same
        # passband. Retire only overlapping intervals from future replays.
        for hz, width, first, stop in restrictions:
            db.execute(
                """delete from intervals where path=? and abs(hz-?)*2 < width+?
                   and sample_offset<? and round(json_extract(cut,'$.stop')*?)>?""",
                (path, hz, width, stop, m.rate_hz, first),
            )
    # Only a committed recording releases the private restart material.
    checkpoint.discard(work)
