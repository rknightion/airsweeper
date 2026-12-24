"""Replay specified SigMF channels with a bounded process pool and one durable writer."""

from __future__ import annotations

import multiprocessing as mp
import time
from collections.abc import Sequence
from concurrent import futures
from pathlib import Path

from airsweeper import telemetry
from airsweeper.sigmf import RecordingError

from . import amateur, store
from .decode import EXTRA, Request, Work, init_worker, reader_version, registry, scan
from .stream import Tuning


def parse(channels: Sequence[str]) -> tuple[Request, ...]:
    readers = registry()
    plan = []
    for text in channels:
        try:
            centre, width, name = text.split(":")
            tune = Tuning(int(centre), int(width))
        except ValueError as exc:
            raise ValueError("expected HZ:WIDTH:DETECTOR") from exc
        if tune.centre <= 0 or tune.width <= 0 or (name not in readers and name not in EXTRA):
            raise ValueError("expected a positive tuning and width and a known channel detector")
        if (
            name in {"packet-pocsag", "packet-flex", "packet-dmr", "packet-dcs"}
            and tune.width > 25000
        ):
            raise ValueError("word counts require a narrow channel up to 25000 Hz")
        if name.startswith("listen-") and name[7:] in amateur.FUTURE and tune.width > 25000:
            raise ValueError("long slots require a narrow channel up to 25000 Hz")
        plan.append(Request(tune, name, reader_version(name)))
    requests = tuple(dict.fromkeys(plan))
    if len({(r.tuning.centre, r.decoder) for r in requests}) != len(requests):
        raise ValueError("use one width per frequency and decoder")
    return requests


class Incomplete(Exception):
    """Ensure the store marks a run with failed work as failed."""


def run(
    folder: Path,
    paths: Sequence[Path],
    channels: Sequence[str],
    jobs: int,
    audit: int,
    gated: bool,
    repeat: bool,
    retain: bool = False,
    from_cache: bool = False,
    cache_types: tuple[str, ...] = (),
    cache_limit: int = 0,
) -> bool:
    """Process captures in input order. A later run reclaims incomplete channel attempts."""
    if not 1 <= jobs <= 64 or not 0 <= audit <= 100:
        raise ValueError("expected 1 to 64 jobs and an audit percentage between 0 and 100")
    if cache_limit < 0 or bool(cache_types) != bool(cache_limit) or (cache_types and not retain):
        raise ValueError("use --retain, --cache-type and a positive --cache-mb together")
    requests = parse(channels)
    if not retain and (
        from_cache
        or any(r.decoder == "observe" or r.decoder.startswith("listen-") for r in requests)
    ):
        raise ValueError("private channel output requires --retain")
    files: dict[Path, None] = {}
    for source in paths:
        for path in sorted(source.rglob("*.sigmf-meta")) if source.is_dir() else [source]:
            if source.is_dir() and path.absolute().is_relative_to(folder.absolute() / "intervals"):
                continue
            if path.suffix != ".sigmf-meta":
                raise ValueError("expected SigMF metadata or a folder")
            files[path.absolute()] = None
    if not files:
        raise ValueError("no recording metadata")
    telemetry.init(
        "radio-harvest", instance="main", source=__file__, decoders=set(registry()) | EXTRA
    )
    try:
        telemetry.update(files_waiting=len(files))
        with (
            store.connect(
                folder,
                {"gated": gated, "audit": audit, "retain": retain, "from_cache": from_cache},
                {r.decoder for r in requests},
            ) as (db, run_id),
            futures.ProcessPoolExecutor(
                jobs, mp_context=mp.get_context("spawn"), initializer=init_worker
            ) as pool,
        ):
            pending: dict[futures.Future, tuple[Work, telemetry.Job]] = {}
            done = errors = skipped = 0

            def collect() -> None:
                nonlocal done, errors
                ready, _ = futures.wait(pending, return_when=futures.FIRST_COMPLETED)
                for future in ready:
                    work, job = pending.pop(future)
                    try:
                        rows, failures, duration, checksum = future.result()
                        job.phase("write")
                        start = time.monotonic()
                        store.finish(db, run_id, work, rows, failures, duration, checksum)
                        job.stage("write", time.monotonic() - start)
                    except BaseException as exc:
                        job.finish(error=exc)
                        raise
                    error = next(iter(failures.values()), None)
                    job.finish(error=error, reported=bool(error), seconds=duration)
                    if error:
                        errors += 1
                    else:
                        done += 1
                    telemetry.update(files_waiting=len(files) - done - errors - skipped)

            try:
                for path in files:
                    if len(pending) >= jobs:
                        collect()
                    try:
                        work = store.claim(
                            db,
                            path,
                            requests,
                            audit,
                            gated,
                            repeat,
                            folder,
                            retain,
                            from_cache,
                            cache_types,
                            cache_limit,
                        )
                    except (OSError, RecordingError, ValueError) as exc:
                        telemetry.start().finish(error=exc)
                        errors += 1
                        telemetry.update(files_waiting=len(files) - done - errors - skipped)
                        continue
                    if not work:
                        skipped += 1
                        telemetry.update(files_waiting=len(files) - done - errors - skipped)
                        continue
                    job = telemetry.start()
                    job.phase("queue")
                    pending[pool.submit(scan, work, job.token)] = (work, job)
                while pending:
                    collect()
            except BaseException:
                pool.terminate_workers()
                for _, pending_job in pending.values():
                    pending_job.log("skip", reason="Interrupted")
                    pending_job.finish()
                raise
            print(f"{done} completed, {errors} failed, {skipped} unchanged or outside coverage")
            if errors:
                raise Incomplete
            return True
    except Incomplete:
        return False
    finally:
        telemetry.shutdown()
