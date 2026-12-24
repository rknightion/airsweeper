"""Replay specified SigMF channels with a bounded process pool and one durable writer."""

from __future__ import annotations

import multiprocessing as mp
import sys
import threading
import time
from collections.abc import Sequence
from concurrent import futures
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from pathlib import Path

from airsweeper import telemetry
from airsweeper.sigmf import RecordingError

from . import amateur, amateur_policy, store
from .decode import EXTRA, Request, Work, init_worker, reader_version, registry, scan
from .stream import Tuning


def parse(channels: Sequence[str]) -> tuple[Request, ...]:
    readers = registry()
    plan = []
    for text in channels:
        try:
            centre, width, name, *why = text.split(":")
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
        is_amateur = name.startswith("listen-") and name[7:] in amateur.AMATEUR
        if why and (not is_amateur or len(why) != 1 or why[0] not in amateur_policy.REASONS):
            raise ValueError("expected an amateur admission reason")
        reason = why[0] if why else "band-plan" if is_amateur else None
        plan.append(Request(tune, name, reader_version(name), reason))
    requests = tuple(dict.fromkeys(plan))
    if len({(r.tuning.centre, r.decoder) for r in requests}) != len(requests):
        raise ValueError("use one width per frequency and decoder")
    return requests


class Incomplete(Exception):
    """Ensure the store marks a run with failed work as failed."""


WORKER_TIMEOUT = 3600
EXIT_TIMEOUT = 15


class _WorkerTimeout(TimeoutError):
    """A recording or a worker exit exceeded its deadline."""


class _Workers(mp.context.SpawnContext):
    """Keep handles to just this pool, including during executor shutdown."""

    def __init__(self):
        self.children = []
        self.results = None

    def SimpleQueue(self):
        self.results = super().SimpleQueue()
        return self.results

    # The executor calls this factory. The stub declares only the default class.
    def Process(self, *args, **kwargs):  # ty: ignore[incompatible-attribute-override]
        child = super().Process(*args, **kwargs)
        self.children.append(child)
        return child

    def stop(self):
        for child in self.children:
            if child.pid is not None and child.is_alive():
                child.kill()
        # The manager may be inside recv() on a half-written reply. The parent
        # holds the last writer after the children die. Leave its reader open
        # for the manager to drain and detect EOF. CPython exposes only
        # two-ended close() publicly, which also invalidates that reader.
        if self.results is not None:
            self.results._writer.close()  # ty: ignore[missing-attribute]


@contextmanager
def _pool(jobs: int):
    workers = _Workers()
    executor = futures.ProcessPoolExecutor(jobs, mp_context=workers, initializer=init_worker)
    try:
        yield executor
    except BaseException:
        workers.stop()
        raise
    finally:
        # A worker can return its last result then hang in interpreter exit.
        # Calling kill_workers here would need the same lock as the join.
        expired = threading.Event()

        def abort():
            expired.set()
            workers.stop()

        timer = threading.Timer(EXIT_TIMEOUT, abort)
        timer.start()
        try:
            executor.shutdown(cancel_futures=True)
        finally:
            timer.cancel()
            timer.join(timeout=1)
    if expired.is_set():
        raise _WorkerTimeout("harvest worker timed out during exit")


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
    worker_timeout: int | None = None,
) -> bool:
    """Process captures in input order. A later run reclaims incomplete channel attempts."""
    if not 1 <= jobs <= 64 or not 0 <= audit <= 100:
        raise ValueError("expected 1 to 64 jobs and an audit percentage between 0 and 100")
    if cache_limit < 0 or bool(cache_types) != bool(cache_limit) or (cache_types and not retain):
        raise ValueError("use --retain, --cache-type and a positive --cache-mb together")
    limit = WORKER_TIMEOUT if worker_timeout is None else worker_timeout
    if not 1 <= limit <= threading.TIMEOUT_MAX:
        raise ValueError("expected a positive worker timeout in seconds")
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
            _pool(jobs) as pool,
        ):
            pending: dict[futures.Future, tuple[Work, telemetry.Job, float]] = {}
            done = errors = skipped = 0

            def collect() -> None:
                nonlocal done, errors
                # Finishing other recordings must not extend a stuck worker's deadline.
                deadline = min(end for _, _, end in pending.values())
                ready, _ = futures.wait(
                    pending,
                    timeout=max(0, deadline - time.monotonic()),
                    return_when=futures.FIRST_COMPLETED,
                )
                now = time.monotonic()
                if not ready or any(
                    end <= now and not future.done() for future, (_, _, end) in pending.items()
                ):
                    raise _WorkerTimeout(f"harvest worker timed out after {limit} seconds")
                for future in ready:
                    work, job, _ = pending.pop(future)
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
                    pending[pool.submit(scan, work, job.token)] = (
                        work,
                        job,
                        time.monotonic() + limit,
                    )
                while pending:
                    collect()
            except BaseException:
                for _, pending_job, _ in pending.values():
                    pending_job.log("skip", reason="Interrupted")
                    pending_job.finish()
                raise
            summary = f"{done} completed, {errors} failed, {skipped} unchanged or outside coverage"
            if errors:
                print(summary)
                raise Incomplete
        print(summary)
        return True
    except (_WorkerTimeout, BrokenProcessPool) as exc:
        reason = (
            str(exc) if isinstance(exc, _WorkerTimeout) else "harvest worker exited unexpectedly"
        )
        print(f"{reason}. Run harvest again to retry unfinished recordings.", file=sys.stderr)
        return False
    except Incomplete:
        return False
    finally:
        telemetry.shutdown()
