"""Choose retained intervals by event metadata and run just the outstanding checks."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import LiteralString

from airsweeper import diagnostics, listen_store, telemetry
from airsweeper.sigmf import Meta, RecordingError

from . import Incomplete, parse, slices, store
from .calls import MAX_SAMPLES, RATE
from .decode import Work, build, reader_context, reader_minimum_rate, scan


def where(args: argparse.Namespace) -> tuple[LiteralString, list]:
    terms: list[LiteralString] = []
    values = []
    for clause, arg in (
        ("origin=?", args.decoder),
        ("build_id=?", args.version),
        ("protocol=?", args.protocol),
        ("kind=?", args.kind),
        ("group_id=?", args.group),
        ("hz=?", args.frequency_hz),
    ):
        if arg is not None:
            terms.append(clause)
            values.append(arg)
    for clause, stamp in (("at_utc>=?", args.after), ("at_utc<?", args.before)):
        if stamp:
            dt = datetime.fromisoformat(stamp)
            if dt.utcoffset() is None:
                raise ValueError("time needs a UTC offset")
            terms.append(clause)
            values.append(
                dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
            )
    return " and ".join(terms) or "true", values


def inventory(db: sqlite3.Connection, args: argparse.Namespace) -> Iterator[tuple]:
    """Expose only location and tuning to the planner. Never fetch decoded fields."""
    condition, values = where(args)
    if args.source == "sqlite":
        for table, kind in (
            ("observations", "'signal'"),
            ("calls", "'call'"),
            ("messages", "case when length(text)>0 then 'message' else 'frame' end"),
        ):
            if args.kind and args.kind not in kind:
                continue
            group = "group_id" if table == "observations" else "null"
            origin = "json_extract(fields,'$.decoder')" if table == "observations" else "decoder"
            query = f"""select path,hz,first_sample,width,uid,count(*) from (
                select i.uid,coalesce(i.location,r.path) path,frequency_hz hz,
                coalesce(json_extract(fields,'$.window_first'),sample_offset) first_sample,
                coalesce(json_extract(fields,'$.window_width_hz'),json_extract(fields,'$.width_hz')) width, {origin} origin,
                json_extract(fields,'$.decoder_version') build_id,
                protocol,{kind} kind,{group} group_id,utc at_utc
                from {table} e join recordings r on e.recording=r.id
                left join recording_identity i on i.recording=r.id
                where coalesce(json_extract(fields,'$.metadata_only'),0)=0
                ) where {condition} group by path,hz,first_sample,width,uid"""
            yield from db.execute(query, values)
        return
    query = f"""select path,hz,first_sample,width,uid,count(*) from (
        select replace(r.uid::text,'-','') uid,r.path,e.freq_hz hz,coalesce((e.fields->>'window_first')::bigint,e.sample_start) first_sample,coalesce((e.fields->>'window_width_hz')::integer,e.bandwidth_hz) width,
        d.name origin,d.version build_id,p.name protocol,e.kind::text kind,
        g.label group_id,e.t at_utc from event e join recording r on r.id=e.recording_id
        join decoder d on d.id=e.decoder_id left join protocol p on p.id=e.protocol_id
        left join signal_shape s on s.event_id=e.id left join signal_group g on g.id=s.group_id
        where coalesce((e.fields->>'metadata_only')::boolean,false)=false
        ) q where {condition.replace("?", "%s")} group by path,hz,first_sample,width,uid"""
    try:
        import os
        import stat

        dsn = ""
        if args.dsn_file:
            info = args.dsn_file.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("private database settings required")
            dsn = args.dsn_file.read_text().strip()
        pg = import_module("psycopg")
        with (
            pg.connect(
                dsn,
                options="-c default_transaction_read_only=on -c statement_timeout=60000 -c search_path=radio,public",
                connect_timeout=10,
            ) as source,
            source.cursor(name="intervals") as cursor,
        ):
            cursor.execute(query, values)
            yield from cursor
    except Exception as exc:
        raise ValueError("PostgreSQL selection failed. Check psycopg and libpq settings.") from exc


@dataclass
class Plan:
    matches: int = 0
    missing: int = 0
    unavailable_original: int = 0
    unindexed: int = 0
    seconds: float = 0
    size: int = 0


def capture_id(path: str, meta: Meta, cut: dict) -> str:
    """Mirror the writer even for streams whose length was unknown at open."""
    return listen_store.identity(
        {
            "path": str(Path(path).parent / meta.file),
            "checksum": cut.get("checksum"),
            "hz": meta.centre_hz,
            "fs": meta.rate_hz,
            "radio": meta.radio,
            "start": meta.start,
            "samples": meta.samples,
        }
    )


def metadata_paths(db: sqlite3.Connection) -> dict[str, list[str]]:
    """Index original sample names once, including captures now available only as slices."""
    if db.execute("select 1 from sqlite_schema where name='indexed_input'").fetchone():
        names = db.execute("select path,json_extract(stamp,'$[1]') from indexed_input")
    else:
        names = db.execute("select path,json_extract(meta,'$.file') from intervals group by path")
    result: dict[str, list[str]] = {}
    for path, filename in names:
        source = str(Path(path).parent / filename)
        result.setdefault(source, []).append(path)
    return result


def locate(
    args: argparse.Namespace, folder: Path, plan: Plan, meta_path: str, meta: Meta, cut: dict
) -> bool:
    name = cut["name"]
    file = folder / "intervals" / (name + (".sigmf-data.zst" if cut.get("sigmf") else ""))
    if len(name) != 64 or any(c not in "0123456789abcdef" for c in name):
        raise ValueError("invalid interval name")
    sidecar = folder / "intervals" / (name + ".sigmf-meta")
    # The indexed cut may have been made for a different reader on this tuning.
    minimum_rate = max(cut["rate"], reader_minimum_rate(args.reader, meta.rate_hz))
    if (
        args.read_from in ("cache", "auto")
        and cut["rate"] >= minimum_rate
        and not file.is_symlink()
        and file.is_file()
        and (not cut.get("sigmf") or (sidecar.is_file() and not sidecar.is_symlink()))
    ):
        plan.size += file.stat().st_size
    else:
        other = (
            slices.external(args.slices, meta, cut, minimum_rate)
            if args.slices and args.read_from in ("auto", "slice")
            else None
        )
        if other is None and args.read_from in ("auto", "original"):
            other = (Path(meta_path), meta)
        if other is None:
            return False
        source, raw = other
        if raw.rate_hz < minimum_rate or not (source.parent / raw.file).is_file():
            return False
        cut.update(source_path=str(source), input_meta=asdict(raw), minimum_rate=minimum_rate)
        plan.size += slices.bytes_needed(source, raw, cut)
        if raw.file.endswith(".zst") and not raw.frames:
            plan.unindexed += 1
    plan.seconds += cut["stop"] - cut["start"]
    return True


def _passes(cut, reader):
    return [
        p for p in cut.get("passes", ()) if "packet-" + p["mode"] == reader and p["hz"] == cut["hz"]
    ]


def following(
    work: Work, db: sqlite3.Connection, args: argparse.Namespace, plan: Plan, seconds: float
) -> Work | None:
    """Fetch lookahead along the same passband. Leave future windows unclaimed."""
    rate = work.meta.rate_hz
    path = str(work.path)
    targets = {round(c["start"] * rate): c for c in work.saved}
    cuts = targets.copy()
    for first, cut in reversed(targets.items()):
        stop = round(cut["stop"] * rate)
        end = stop + round(seconds * rate)
        for link in _passes(cut, args.reader):
            end = max(end, round(link["end"] * rate))
        if stop >= end:
            continue
        for offset, meta_text, text in db.execute(
            """select sample_offset,meta,cut from intervals
            where path=? and hz=? and width=? and sample_offset>?
            order by sample_offset""",
            (path, cut["hz"], cut["width"], first),
        ):
            if offset > stop or stop >= end or offset in cuts:
                break
            item = json.loads(text)
            if capture_id(path, Meta(**json.loads(meta_text)), item) != capture_id(
                path, work.meta, cut
            ):
                break
            if not locate(args, work.folder, plan, path, work.meta, item):
                plan.missing += 1
                return None
            item["warm_up"] = True
            cuts[offset] = item
            stop = round(item["stop"] * rate)
    return replace(work, saved=tuple(cuts[k] for k in sorted(cuts)))


def history(
    work: Work, db: sqlite3.Connection, args: argparse.Namespace, plan: Plan
) -> Work | None:
    """Load contiguous context once. Only the requested windows may be replaced."""
    ctx = reader_context(args.reader)
    seconds = ctx.before
    # A replay follows the owned call up to the part limit.
    ahead = MAX_SAMPLES / RATE if ctx.adjacent else ctx.ahead
    # A checked packet may remove a signal row in the middle of a
    # Doppler track. Its cached cut is still needed for coherent replay.
    passes = any(_passes(cut, args.reader) for cut in work.saved)
    if not seconds and not passes:
        return following(work, db, args, plan, ahead) if ahead else work
    rate = work.meta.rate_hz
    path = str(work.path)
    targets = {round(c["start"] * rate): c for c in work.saved}
    cuts = targets.copy()
    # Process targets in order. A previously loaded window already has
    # enough earlier context for every later verification point.
    for first, cut in targets.items():
        start = first
        begin = first - round(seconds * rate)
        for link in _passes(cut, args.reader):
            begin = min(begin, round(link["start"] * rate))
        for offset, meta_text, prior in db.execute(
            """select sample_offset,meta,cut from intervals
            where path=? and hz=? and width=? and sample_offset<?
            order by sample_offset desc""",
            (path, cut["hz"], cut["width"], first),
        ):
            if start <= begin or offset in cuts:
                break
            previous = json.loads(prior)
            if round(previous["stop"] * rate) < start:
                break
            if capture_id(path, Meta(**json.loads(meta_text)), previous) != capture_id(
                path, work.meta, cut
            ):
                break
            if not locate(args, work.folder, plan, path, work.meta, previous):
                plan.missing += 1
                return None
            previous["warm_up"] = True
            cuts[offset] = previous
            start = offset
    expanded = replace(work, saved=tuple(cuts[k] for k in sorted(cuts)))
    return following(expanded, db, args, plan, ahead) if ahead or passes else expanded


def select(
    db: sqlite3.Connection, args: argparse.Namespace, folder: Path, plan: Plan
) -> list[Work]:
    selected = {}
    seen = set()
    paths = metadata_paths(db)
    old = db.execute("select 1 from sqlite_schema where name='interval_work'").fetchone()
    for path, hz, offset, width, uid, nrows in inventory(db, args):
        plan.matches += nrows
        if offset is None or not path or not hz:
            plan.missing += nrows
            continue
        width = round(width) if width else None
        # Several sidecars can name the same sample file. Check the capture
        # identity before accepting the nearest preceding interval.
        different = False
        for meta_path in paths.get(path, ()):
            row = db.execute(
                """select sample_offset,meta,cut from intervals
                    where path=? and hz=? and width=? and sample_offset<=?
                    order by sample_offset desc limit 1""",
                (meta_path, hz, width, offset),
            ).fetchone()
            if not row:
                continue
            first, meta_text, cut_text = row
            meta = Meta(**json.loads(meta_text))
            cut = json.loads(cut_text)
            current = capture_id(meta_path, meta, cut)
            # The importer stores the first 128 bits as a UUID.
            if uid == (current[:32] if args.source == "postgresql" else current):
                break
            different = True
        else:
            plan.missing += nrows
            if different:
                plan.unavailable_original += nrows
            continue
        if offset >= round(cut["stop"] * meta.rate_hz):
            plan.missing += nrows
            continue
        identity = (meta_path, hz, width, first)
        if identity in seen:
            continue
        seen.add(identity)
        (request,) = parse([f"{hz}:{width}:{args.reader}"])
        if (
            old
            and db.execute(
                """select 1 from interval_work
           where path=? and hz=? and width=? and first=? and decoder=? and version=?
           and build=? and digest=? and state in ('found','empty')""",
                (*identity, args.reader, request.version, build(args.reader), cut["name"]),
            ).fetchone()
        ):
            continue
        if not locate(args, folder, plan, meta_path, meta, cut):
            plan.missing += nrows
            continue
        selected.setdefault((meta_path, request, meta_text, cut.get("checksum")), []).append(cut)
    jobs = [
        Work(
            Path(path),
            Meta(**json.loads(meta)),
            (request,),
            0,
            False,
            folder,
            True,
            tuple(sorted(cuts, key=lambda c: c["start"])),
        )
        for (path, request, meta, _), cuts in selected.items()
    ]
    return [expanded for w in jobs if (expanded := history(w, db, args, plan)) is not None]


def verify_generation(db: sqlite3.Connection, work: Work) -> None:
    # Selection used a read-only snapshot before taking the writer lock.
    # A fresh harvest can replace the whole interval index between the two.
    cut = work.saved[0]
    path = str(work.path)
    row = db.execute(
        """select meta,cut from intervals
        where path=? and hz=? and width=? and sample_offset=?""",
        (path, cut["hz"], cut["width"], round(cut["start"] * work.meta.rate_hz)),
    ).fetchone()
    if not row or capture_id(path, Meta(**json.loads(row[0])), json.loads(row[1])) != capture_id(
        path, work.meta, cut
    ):
        raise ChangedInput


def verify_original(db: sqlite3.Connection, work: Work) -> None:
    expected = db.execute(
        "select stamp from indexed_input where path=?", (str(work.path),)
    ).fetchone()
    if not expected or expected[0] != store.input_stamp(work.path, work.meta):
        raise ChangedInput


class ChangedInput(ValueError):
    """The original is no longer the input that supplied these intervals."""


def run(folder: Path, args: argparse.Namespace) -> bool:
    path = folder / "harvest.db"
    if not path.is_file():
        raise ValueError("no harvest database in the data folder")
    if args.dsn_file and args.source != "postgresql":
        raise ValueError("a settings file requires a PostgreSQL source")
    if args.read_from == "slice" and not args.slices:
        raise ValueError("a slice root is required")
    if args.speed is not None and (not math.isfinite(args.speed) or args.speed <= 0):
        raise ValueError("speed must be positive")
    parse([f"1:1:{args.reader}"])
    info = Plan()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("begin")
        jobs = select(db, args, folder, info)
        rate = None
        if db.execute("select 1 from sqlite_schema where name='replay_times'").fetchone():
            rate = db.execute(
                "select sum(seconds)/nullif(sum(wall),0) from replay_times where decoder=? and build=?",
                (args.reader, build(args.reader)),
            ).fetchone()[0]
    speed = args.speed or rate or 1
    count = sum(not c.get("warm_up") for w in jobs for c in w.saved)
    print(
        f"{info.matches} matched rows, {count} outstanding cuts, {info.missing} unavailable, "
        f"{info.seconds:.3f} recorded seconds, {info.size} bytes, "
        f"estimated {info.seconds / speed:.3f} s at {speed:.3g}x, "
        f"{info.unindexed} unindexed cuts (bytes are upper bounds, counting a full file per unindexed cut)"
    )
    if info.unavailable_original:
        print(f"{info.unavailable_original} matched rows with original no longer available")
    if not args.apply or not jobs:
        return not info.missing
    telemetry.init("radio-harvest", instance="backfill", source=__file__, decoders=[args.reader])
    try:
        with store.connect(folder, {"backfill": args.reader}) as (db, ident):
            db.execute("""create table if not exists backfill_failures(
                path text,hz integer,width integer,decoder text,build text,first integer,
                reason text,attempts integer,primary key(path,hz,width,decoder,build,first)
            ) without rowid""")
            failed = 0
            telemetry.update(files_waiting=len(jobs))
            for index, work in enumerate(jobs):
                targets = tuple(c for c in work.saved if not c.get("warm_up"))
                keys = [
                    (
                        str(work.path),
                        c["hz"],
                        c["width"],
                        args.reader,
                        build(args.reader),
                        round(c["start"] * work.meta.rate_hz),
                    )
                    for c in targets
                ]
                error = None
                start = time.monotonic()
                job = telemetry.start()
                try:
                    job.phase("load")
                    # Re-read the restrictions under the writer lock. A prior job
                    # may have just recognised a protected service on this input.
                    verify_generation(db, work)
                    work = replace(work, protected=store.restrictions(db, work.path))
                    uses_original = any(c.get("source_path") == str(work.path) for c in work.saved)
                    if uses_original:
                        verify_original(db, work)
                    output = scan(work, job.token)
                    if uses_original:
                        verify_original(db, work)
                    error = next(iter(output[1].values()), None)
                    if error:
                        raise Incomplete
                    job.phase("write")
                    writing = time.monotonic()
                    if reader_context(args.reader).owns_overlap:
                        # Replace only the owned time range. The bank overlap
                        # can contain a frame from an earlier completed cut.
                        previous = {
                            b["start"]: a["stop"]
                            for a, b in zip(work.saved, work.saved[1:], strict=False)
                        }
                        targets = tuple(
                            {**c, "start": max(c["start"], previous.get(c["start"], 0))}
                            for c in targets
                        )
                    store.finish(db, ident, replace(work, saved=targets), *output)
                    job.stage("write", time.monotonic() - writing)
                    seconds = sum(c["stop"] - c["start"] for c in work.saved)
                    with db:
                        db.executemany(
                            """delete from backfill_failures where path=? and hz=? and width=?
                            and decoder=? and build=? and first=?""",
                            keys,
                        )
                        db.execute(
                            "insert into replay_times values(?,?,?,?)",
                            (args.reader, build(args.reader), seconds, time.monotonic() - start),
                        )
                    job.finish(seconds=seconds)
                except (
                    Incomplete,
                    OSError,
                    ValueError,
                    RecordingError,
                    sqlite3.IntegrityError,
                ) as exc:
                    # Keep failed intervals retryable. Save only the exception type.
                    reason = error or type(exc).__name__
                    job.finish(error=reason, reported=bool(error))
                    failed += 1
                    with db:
                        db.executemany(
                            """insert into backfill_failures values(?,?,?,?,?,?,?,1)
                            on conflict do update set reason=excluded.reason,attempts=attempts+1""",
                            [(*key, reason) for key in keys],
                        )
                except BaseException as exc:
                    job.finish(error=exc)
                    raise
                finally:
                    telemetry.update(files_waiting=len(jobs) - index - 1)
            if failed:
                print(f"{failed} failed, {len(jobs) - failed} completed")
                raise Incomplete
        return not info.missing
    except Incomplete:
        return False
    finally:
        if diagnostics.current() is None:
            telemetry.shutdown()
