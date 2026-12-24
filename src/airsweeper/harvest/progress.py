"""A monotonic run clock and aggregate progress shared by the reader and service."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path


def write(path: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(value, out, separators=(",", ":"), allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def read(path: Path) -> dict:
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def worker_limit(jobs: int) -> int:
    """Return the current admission limit within the pinned worker ceiling."""
    source = os.environ.get("AIRSWEEPER_RUN_CLOCK")
    limit = read(Path(source)).get("worker_limit", jobs) if source else jobs
    if type(limit) is not int or not 1 <= limit <= jobs:
        raise ValueError("invalid worker limit")
    return limit


def now() -> float:
    source = os.environ.get("AIRSWEEPER_RUN_CLOCK")
    if not source:
        return time.monotonic()
    state = read(Path(source))
    return state.get("frozen", time.monotonic()) - state.get("offset", 0)


def publish(
    folder, total, done, waiting, workers, start, error=None, state="running", *, unchanged=0
):
    current = now()
    active = current - start
    rate = (done - unchanged) / active if active > 0 else 0.0
    snapshot = {
        "state": state,
        "total": total,
        "done": done,
        "open": len(workers),
        "waiting": waiting,
        "workers": [
            {"slot": slot, "idle_seconds": max(0, current - clock[0]), "windows": int(clock[1])}
            for slot, clock in workers
        ],
        "recordings_per_second": rate,
        "remaining_seconds": (waiting + len(workers)) / rate if rate else None,
        "last_error": error,
    }
    write(folder / "progress.json", snapshot)
    try:
        from importlib import import_module

        consume = import_module("airsweeper.harvest.metrics").consume
    except ModuleNotFoundError as exc:
        if exc.name != "airsweeper.harvest.metrics":
            raise
        from airsweeper import telemetry

        telemetry.update(files_waiting=waiting + len(workers))
    else:
        consume(snapshot)
    return snapshot
