"""Command and recording lifetimes. Only the optional telemetry module owns providers."""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from importlib.util import find_spec
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from airsweeper.telemetry import Job

_PARENT = "_AIRSWEEPER_PARENT"
_current: ContextVar[Activity | None] = ContextVar("activity", default=None)


@dataclass
class Activity:
    job: Job
    seconds: float = 0
    error: BaseException | str | None = None
    reported: bool = False
    child_error: BaseException | str | None = None

    # Batch the hot detector loop. A busy recording can have many more
    # candidates than the bounded export queue has slots.
    decoding: dict[str, float] = field(default_factory=dict)
    checks: Counter[str] = field(default_factory=Counter)
    checking: dict[str, float] = field(default_factory=dict)

    def finish(self) -> None:
        for family, duration in self.decoding.items():
            self.job.stage("decode", duration, family)
        for name, passed in self.checks.items():
            self.job.stage("verify", self.checking[name], name, passed=passed)
        self.job.finish(self.error, self.seconds, reported=self.reported)


def current() -> Activity | None:
    return _current.get()


def token() -> dict | None:
    active = current()
    return active.job.token if active else None


def child_env(parent: dict | None) -> dict[str, str]:
    """Pass only the trace context to a new airsweeper process."""
    return {_PARENT: json.dumps(parent)} if parent else {}


def log(event: str, reason: BaseException | str | None = None, *, code: int | None = None) -> None:
    if active := current():
        active.job.log(event, reason, exit_code=code)


def init(role: str) -> bool:
    if os.environ.get("OTEL_SDK_DISABLED", "").lower() == "true" or not any(
        os.environ.get(f"OTEL_EXPORTER_OTLP_{prefix}ENDPOINT")
        for prefix in ("", "TRACES_", "METRICS_", "LOGS_")
    ):
        return False
    if find_spec("opentelemetry") is None or find_spec("opentelemetry.sdk") is None:
        return False
    from airsweeper import telemetry
    from airsweeper.taxonomy import load

    if role in ("harvest", "backfill"):
        from airsweeper.harvest.decode import EXTRA, registry

        telemetry.init(
            "radio-harvest",
            "main" if role == "harvest" else role,
            __file__,
            decoders=set(registry()) | EXTRA,
        )
        return True
    types = load()
    readers = ()
    if role == "listen":
        from airsweeper.listen import DATA_MODES, FLAGS, analogue

        readers = ("auto", "aprs", *DATA_MODES, *FLAGS, *analogue.PROFILES)
    telemetry.init(
        "airsweeper",
        role,
        __file__,
        decoders=(*readers, *types, *sorted({t.family for t in types.values()})),
    )
    return True


@contextmanager
def command(role: str, *, worker: bool = False) -> Generator[Activity | None]:
    if not init(role):
        yield None
        return
    from airsweeper import telemetry

    try:
        try:
            parent = json.loads(os.environ.pop(_PARENT, "null"))
        except ValueError:
            parent = None
        with operation(None, parent, "worker" if worker else "command") as run:
            yield run
    finally:
        telemetry.shutdown()


@contextmanager
def operation(
    name: str | None, parent: dict | None, kind: str = "recording"
) -> Generator[Activity | None]:
    if parent is None and kind == "recording":
        yield None
        return
    from airsweeper import telemetry

    job = telemetry.start(name, parent=parent, kind=kind)
    if not job.token:
        yield None
        return
    active = Activity(job)
    before = _current.set(active)
    try:
        yield active
    except BaseException as error:
        active.error = error
        active.reported = error is active.child_error or (
            error.__cause__ is not None and error.__cause__ is active.child_error
        )
        raise
    finally:
        _current.reset(before)
        active.finish()
        if active.error and (outer := current()):
            outer.child_error = active.error


@contextmanager
def phase(name: str) -> Generator[None]:
    active = current()
    if not active:
        yield
        return
    active.job.phase(name)
    began = time.monotonic()
    try:
        yield
    finally:
        active.job.stage(name, time.monotonic() - began)


def failure(error: BaseException) -> None:
    """Report a handled failure once without exposing its message."""
    if parent := token():
        from airsweeper import telemetry

        telemetry.start(parent=parent, kind="worker").finish(error)


def waiting(count: int) -> None:
    if current():
        from airsweeper import telemetry

        telemetry.update(files_waiting=count)


reader_job: ContextVar[Job | None] = ContextVar("radio_reader", default=None)


def run_program(command, *, check, restarted=False, **kwargs):
    """Time one invocation. Only the allowlisted executable and exit status leave here."""
    import subprocess

    job = reader_job.get()
    if job is None and (active := current()):
        job = active.job
    if job is None:
        return subprocess.run(command, check=check, **kwargs)
    began = time.monotonic()
    code = None
    try:
        result = subprocess.run(command, check=check, **kwargs)
        code = result.returncode
        return result
    except subprocess.CalledProcessError as exc:
        code = exc.returncode
        raise
    finally:
        job.child(command[0], time.monotonic() - began, code, restarted=restarted)


def pooled(seconds, code, restarted):
    if job := reader_job.get():
        job.child("dsd-fme", seconds, code, restarted=restarted)
