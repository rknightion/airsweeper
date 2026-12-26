"""Opt-in radio job telemetry. Install the otel extra and set an OTLP HTTP endpoint.

Call init in each process after spawning. Pass only job.token to other processes.
Jobs can overlap. The SDK starts each span locally so the caller can pass its
sampling decision on immediately. The dispatch thread owns exporter work. No
application logger, command arguments, exception text or decoded values are read.
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import logging
import math
import os
import queue
import re
import signal
import sys
import threading
import time
import uuid
from collections import Counter
from pathlib import Path

from airsweeper.diagnostics import reader_job

_PHASES = (
    "idle",
    "queue",
    "process",
    "load",
    "stage",
    "transform",
    "gate",
    "cut",
    "decode",
    "encode",
    "write",
    "verify",
    "done",
    "error",
)
_GAUGES = {
    "paused": ("paused", "1"),
    "oldest": ("queue.oldest", "s"),
    "files_done": ("files.done", "{file}"),
    "files_open": ("files.open", "{file}"),
    "seconds_total": ("seconds.total", "s"),
    "errors": ("files.errors", "{file}"),
    "crashes": ("crashes", "{crash}"),
    "expired": ("claims.expired", "{file}"),
    "heartbeat_age": ("heartbeat.age", "s"),
    "fetched": ("fetch.bytes", "By"),
    "published": ("publish.bytes", "By"),
    "free_bytes": ("disk.free", "By"),
    "load_delay": ("load.delay", "s"),
    "files_waiting": ("files.waiting", "{file}"),
    "seconds_done": ("seconds.done", "s"),
    "seconds_waiting": ("seconds.waiting", "s"),
    "speed": ("speed", "1"),
    "input_wait": ("input.wait", "s"),
    "finish_time": ("finish.time", "s"),
    "elapsed": ("elapsed", "s"),
    "active": ("active", "1"),
    "heartbeat": ("heartbeat", "s"),
    "memory": ("memory", "By"),
    "phase": ("phase", "1"),
    "lost": ("lost", "{event}"),
}
_EVENTS = {
    "start",
    "phase",
    "progress",
    "slow",
    "retry",
    "skip",
    "failure",
    "file_done",
    "finish",
    "child",
    "queue",
}
# Fixed dimensions. Unknown detector families share one series.
_DECODERS = frozenset(
    [
        "dmr",
        "dmr_sync",
        "conversations",
        "dpmr",
        "nxdn",
        "nxdn48",
        "nxdn96",
        "p25",
        "p25p1",
        "p25p2",
        "dstar",
        "ysf",
        "pager",
        "dsd",
        "wide",
        "packet",
        "zwave_r2",
        "fsk_30k",
        "gb_sun_fsk",
        "cc_packet_76k",
        "dcs_134",
        "pocsag_512_fsk",
        "eurochron",
        "repeated_ppm",
        "nav_ident",
        "ofdm_15k",
        "il2p",
        "fx25",
        "ysf_header",
        "toyota_tpms",
        "si443x_packet",
        "ramses2",
        "deltadore_x3d",
        "pocsag",
        "flex",
        "ax25",
        "ethernet",
        "lora",
        "tetra",
        "wmbus",
        "mpt",
        "sonde",
        "mbus_2400",
        "v23_kermit",
        "ffsk_sync_3b28",
        "ofdm",
        "wize_ld1200",
        "pn9_2400",
        "telemetry_4fsk",
        "paired",
        "pulse_train",
        "telemetry",
        "sensor_crc8",
        "rtl",
        "fhss",
        "e9ca",
    ]
)
_SIGNALS = ("traces", "metrics", "logs")
_run: _Run | None = None
_INIT_ERRORS = (OSError, RuntimeError, ValueError, TypeError)
_SDK_ERRORS = (ImportError, AttributeError, *_INIT_ERRORS)


def _instance(role):
    # Accept a stable operator-selected alias. Never infer one from the host name.
    for pair in os.getenv("OTEL_RESOURCE_ATTRIBUTES", "").split(","):
        key, _, value = pair.partition("=")
        if key.strip() == "service.instance.id" and re.fullmatch("[a-zA-Z0-9-]{1,48}", value):
            return value + "-" + role
    return str(uuid.uuid4())


def _number(n):
    return isinstance(n, (float, int)) and 0 <= n < 2**63 and math.isfinite(n)


def _failure(exc):
    # Never call str(exc), format_exception, or inspect frame locals.
    cls = type(exc).__name__ if isinstance(exc, BaseException) else exc
    if not isinstance(cls, str) or not re.fullmatch(
        r"(?:AlreadyDone|DamagedInput|Encrypted|NoCoverage|Disabled|TimeLimit|MissingTool|"
        r"[A-Z][A-Za-z]{0,40}(?:Error|Failed|Timeout|Exception)|Exception|Cancelled|PreviousAttempt|Interrupted|ExitCode|Signal)",
        cls,
    ):
        cls = "Error"
    message = "Operation failed"
    if isinstance(exc, OSError) and isinstance(exc.errno, int) and 0 < exc.errno < 256:
        message = os.strerror(exc.errno)
    frames = []
    tb = exc.__traceback__ if isinstance(exc, BaseException) else None
    while tb and len(frames) < 24:
        code = tb.tb_frame.f_code
        frames.append(f"{os.path.basename(code.co_filename)}:{tb.tb_lineno} in {code.co_name}")
        tb = tb.tb_next
    return {
        "exception.type": cls,
        "exception.message": message,
        "exception.stacktrace": "\n".join(frames) or "No local traceback",
    }


def _decoder(value, allowed):
    if not isinstance(value, str):
        return "other"
    key = (
        re.sub(r"_\d{3,6}(?=_|$)", "", value.lower())
        if value.lower() not in allowed
        else value.lower()
    )
    return key if key in allowed else "other"


def _phase(name):
    # Keep the old spelling as input for one release.
    return "process" if name == "record" else name


class Job:
    """A recording or worker operation. Its token contains no recording metadata."""

    def __init__(self, owner=None, token=None):
        self._owner = owner
        self.token = token
        self.running = None
        self.outcomes = Counter()
        self.input_seconds = 0.0
        self.reading_since = None

    @contextlib.contextmanager
    def input_read(self):
        """Time file reads separately from channelisation and reader execution."""
        self.reading_since = time.monotonic()
        try:
            yield
        finally:
            self.input_seconds += time.monotonic() - self.reading_since
            self.reading_since = None

    @contextlib.contextmanager
    def reader(self, name):
        """One in-flight call per job. Sample live age without queueing each window."""
        if not self._owner:
            yield
            return
        key = _decoder(name, self._owner.allowed)
        before = reader_job.set(self)
        self.running = (key, time.monotonic())
        try:
            yield
        except BaseException:
            self.outcomes[key, "error"] += 1
            raise
        finally:
            self.running = None
            reader_job.reset(before)

    def outcome(self, name, count, *, failed=False):
        if self._owner:
            key = _decoder(name, self._owner.allowed)
            self.outcomes[key, "error" if failed else "found" if count else "empty"] += 1

    def _put(self, action, *args):
        if self.token and self._owner and self._owner.pid == os.getpid():
            self._owner.put(action, self.token["spanId"], *args)

    def phase(self, name):
        name = _phase(name)
        if name in _PHASES:
            self._put("phase", name)

    def stage(
        self,
        name,
        seconds,
        decoder=None,
        passed=0,
        failed=0,
        *,
        version=None,
        build=None,
        results=None,
    ):
        """Record aggregate seconds and check counts, never individual samples."""
        name = _phase(name)
        if self._owner and name in _PHASES and all(_number(v) for v in (seconds, passed, failed)):
            self._put(
                "stage",
                name,
                float(seconds),
                _decoder(decoder, self._owner.allowed) if decoder else "",
                int(passed),
                int(failed),
                version if type(version) is int and 0 <= version < 2**63 else None,
                build if isinstance(build, str) and re.fullmatch("[0-9a-f]{64}", build) else None,
                results if type(results) is int and 0 <= results < 2**63 else None,
            )

    def rows(self, count):
        if _number(count):
            self._put("rows", int(count))

    def log(self, event, reason=None, *, exit_code=None):
        if event in _EVENTS:
            fields = {"radio.reason": _failure(reason)["exception.type"]} if reason else {}
            if isinstance(exit_code, int):
                fields["radio.exit_code"] = exit_code
            self._put("log", event, fields)

    def child(self, command, seconds, exit_code, stderr=b"", *, restarted=False):
        """Record only known program names and whole, known diagnostic lines."""
        if (
            not self._owner
            or not _number(seconds)
            or (exit_code is not None and not isinstance(exit_code, int))
        ):
            return
        executable = os.path.basename(command) if isinstance(command, str) else ""
        if re.fullmatch(r"python[0-9.]*", executable):
            executable = "python"
        if executable not in (
            "python",
            "zstd",
            "ffmpeg",
            "multimon-ng",
            "dsd-fme",
            "rtl_433",
            "satdump",
            "airspy_rx",
            "lame",
        ):
            executable = "native"
        fields = {
            "radio.command": executable,
            "radio.duration": float(seconds),
            "radio.restarted": bool(restarted),
        }
        if exit_code is not None:
            fields["radio.exit_code"] = exit_code
        if stderr:
            fields["radio.stderr"] = "Diagnostic withheld"
            for line in (
                "Broken pipe",
                "Permission denied",
                "No space left on device",
                "Input/output error",
                "Connection refused",
            ):
                if (
                    stderr == line
                    or stderr == line.encode()
                    or stderr == line + "\n"
                    or stderr == (line + "\n").encode()
                ):
                    fields["radio.stderr"] = line
        self._put("log", "child", fields)

    def finish(self, error=None, seconds=0, reported=False):
        if self._owner:
            if self.outcomes:
                self._put("outcomes", dict(self.outcomes))
            self._put(
                "finish",
                _failure(error) if error is not None else {},
                seconds if _number(seconds) else 0,
                reported,
            )
            self._owner = None


def _valid(token):
    return (
        isinstance(token, dict)
        and all(
            isinstance(token.get(k), str)
            and re.fullmatch(f"[0-9a-f]{{{size}}}", token[k])
            and int(token[k], 16)
            for k, size in (("traceId", 32), ("spanId", 16))
        )
        and isinstance(token.get("traceFlags", 1), int)
        and 0 <= token.get("traceFlags", 1) <= 255
    )


def start(recording=None, parent=None, *, kind="recording"):
    if kind not in ("command", "recording", "worker"):
        kind = "recording"
    owner = _run
    if owner and owner.pid == os.getpid() and not owner.closed:
        with contextlib.suppress(*_SDK_ERRORS):
            from opentelemetry import trace
            from opentelemetry.context import Context

            ctx = Context()
            links = []
            if parent is not None and _valid(parent):
                remote = trace.SpanContext(
                    int(parent["traceId"], 16),
                    int(parent["spanId"], 16),
                    is_remote=True,
                    trace_flags=trace.TraceFlags(parent.get("traceFlags", 1)),
                )
                ctx = trace.set_span_in_context(trace.NonRecordingSpan(remote), ctx)
                links = [trace.Link(remote)]
            name = os.path.basename(os.fspath(recording)) if recording else ""
            if not re.fullmatch(
                r"[a-zA-Z0-9_.-]{1,160}[.](?:sigmf-(?:meta|data)(?:[.]zst)?|iq|zst|wav|raw|bin)",
                name,
            ):
                name = ""
            attrs = {"radio.recording": name} if name else {}
            stamp = time.time_ns()
            span = owner.tracer.start_span(
                kind, context=ctx, links=links, start_time=stamp, attributes=attrs
            )
            sc = span.get_span_context()
            token = {
                "traceId": trace.format_trace_id(sc.trace_id),
                "spanId": trace.format_span_id(sc.span_id),
                "traceFlags": int(sc.trace_flags),
            }
            job = Job(owner, token)
            if owner.put("start", token["spanId"], span, attrs, kind, job, stamp=stamp):
                return job
            span.end()
    return Job()


def update(*, worker_idle=None, **gauges):
    """Absolute queue readings, including finish_time in Unix seconds."""
    if _run and _run.pid == os.getpid():
        values = {k: v for k, v in gauges.items() if k in _GAUGES and _number(v)}
        idle = None
        if worker_idle is not None:
            idle = {
                slot: seconds
                for slot, seconds in worker_idle.items()
                if type(slot) is int and 1 <= slot <= 64 and _number(seconds)
            }
        _run.put("update", None, values, idle)


def enabled() -> bool:
    """Skip optional queue accounting when the telemetry SDK is off."""
    return _run is not None and _run.pid == os.getpid() and not _run.closed


def oldest(since: float | None) -> None:
    """Oldest outstanding enqueue time, in Unix seconds. Export only the age."""
    if _run and _run.pid == os.getpid():
        _run.put("oldest", None, since if _number(since) else None)


@contextlib.contextmanager
def queued():
    """All items in a finite snapshot become available together."""
    oldest(time.time())
    try:
        yield
    finally:
        oldest(None)


def _terminate(sig, _frame):
    shutdown()
    signal.signal(sig, signal.SIG_DFL)
    os.kill(os.getpid(), sig)


def shutdown():
    """Normal exit, failure or SIGTERM. Never wait indefinitely for an exporter."""
    global _run
    run, _run = _run, None
    if run and run.pid == os.getpid():
        run.closed = True
        # Wake an idle dispatcher immediately. A full queue is already awake.
        with contextlib.suppress(queue.Full):
            run.q.put_nowait(None)
        if (
            threading.current_thread() is threading.main_thread()
            and signal.getsignal(signal.SIGTERM) is _terminate
        ):
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
        run.thread.join(timeout=0.85 if run.ready else 2.5)
        if run.thread.is_alive():
            with contextlib.suppress(OSError, ValueError, AttributeError):
                sys.stderr.write("Telemetry shutdown timed out. Some events may be missing.\n")


def init(service, instance="main", source=None, *, decoders=()):
    """Start one private provider set per process. Only explicitly configured signals run."""
    global _run
    if _run and _run.pid == os.getpid():
        return
    if os.getenv("OTEL_SDK_DISABLED", "").lower() == "true":
        return
    # Opt in per signal. The SDK resolves the actual URLs, headers and compression.
    signals = {
        s
        for s in _SIGNALS
        if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
        or os.getenv(f"OTEL_EXPORTER_OTLP_{s.upper()}_ENDPOINT")
    }
    if not signals:
        return
    try:
        run = _Run(service, instance, source or __file__, signals)
        run.allowed = _DECODERS.union(
            d.lower()
            for d in tuple(decoders)[:256]
            if isinstance(d, str) and re.fullmatch("[A-Za-z][A-Za-z0-9_.-]{0,47}", d)
        )
        run.thread.start()
        _run = run
        if (
            threading.current_thread() is threading.main_thread()
            and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
        ):
            signal.signal(signal.SIGTERM, _terminate)
    except _SDK_ERRORS:
        return


atexit.register(shutdown)


class _Run:
    def __init__(self, service, instance, source, signals):
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider

        with (Path(source) if Path(source).is_file() else Path(__file__)).open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()[:12]
        node = os.getenv("AIRSWEEPER_HARVEST_NODE", "")
        extra = (
            {"radio.node": node}
            if service == "radio-harvest" and re.fullmatch("[a-z][a-z0-9_-]{0,23}", node)
            else {}
        )
        resource = Resource(
            {
                **extra,
                "service.name": service,
                "service.namespace": "airsweeper",
                "service.version": digest,
                "service.instance.id": _instance(instance),
            }
        )
        # Create spans before returning their tokens. No exporter runs here.
        # The dispatch thread attaches batch processors before ending any span.
        self.tp = TracerProvider(resource=resource, shutdown_on_exit=False)
        self.tracer = self.tp.get_tracer("airsweeper.telemetry")
        self.pid = os.getpid()
        self.closed = False
        self.ready = False
        self.lost = 0
        self.allowed = _DECODERS
        self.q = queue.Queue(512)
        self.thread = threading.Thread(
            target=self.dispatch,
            args=(service, instance, self.tp, signals),
            daemon=True,
            name="radio-otel",
        )

    def put(self, *item, stamp=None):
        try:
            self.q.put_nowait((time.time_ns() if stamp is None else stamp, *item))
            return True
        except queue.Full:
            self.lost += 1
            return False

    def dispatch(self, *config):
        # Optional dependencies and exporter failures must never terminate a radio job.
        try:
            sdk = _Providers(*config)
            self.ready = True
            due = time.monotonic() + 0.5
            while not self.closed or not self.q.empty():
                try:
                    event = self.q.get(timeout=max(0.0, due - time.monotonic()))
                    if event is None:
                        continue
                except queue.Empty:
                    pass
                else:
                    try:
                        sdk.consume(*event)
                    except (
                        ValueError,
                        RuntimeError,
                        TypeError,
                        OSError,
                        OverflowError,
                        KeyError,
                        AttributeError,
                    ):
                        self.lost += 1
                if time.monotonic() >= due:
                    sdk.measure(self.lost)
                    due = time.monotonic() + 10
            sdk.close(self.lost)
        except _SDK_ERRORS:
            self.closed = True


class _Bridge(logging.Handler):
    """Private Python logger. Only emit structured, sanitised events."""

    def __init__(self, logger):
        super().__init__()
        self.logger = logger

    def emit(self, record):
        from opentelemetry.logs import SeverityNumber

        level = {logging.WARNING: SeverityNumber.WARN, logging.ERROR: SeverityNumber.ERROR}.get(
            record.levelno, SeverityNumber.INFO
        )
        self.logger.emit(
            timestamp=record.when,
            context=record.span_context,
            severity_number=level,
            severity_text=record.levelname,
            body=record.msg,
            event_name="radio." + record.msg,
            attributes=record.fields,
        )


class _Providers:
    def __init__(self, service, instance, provider, signals):
        from importlib.metadata import version

        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.logs import LoggerProvider
        from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        self.trace = trace
        self.live = {}
        self.stats = Counter(files_done=0, seconds_done=0)
        self.absolute = {}
        self.oldest = None
        self.began = time.monotonic()
        self.sdk_version = version("opentelemetry-sdk")
        self.labels = {"radio.program": service, "radio.role": instance}
        self.tp = provider
        resource = provider.resource
        if "radio.node" in resource.attributes:
            self.labels["radio.node"] = resource.attributes["radio.node"]
        self.lp = LoggerProvider(resource=resource, shutdown_on_exit=False)
        if "traces" in signals:
            self.tp.add_span_processor(
                BatchSpanProcessor(
                    OTLPSpanExporter(timeout=0.25),
                    max_queue_size=512,
                    max_export_batch_size=128,
                    schedule_delay_millis=500,
                    export_timeout_millis=500,
                )
            )
        if "logs" in signals:
            self.lp.add_log_record_processor(
                BatchLogRecordProcessor(
                    OTLPLogExporter(timeout=0.25),
                    max_queue_size=512,
                    max_export_batch_size=128,
                    schedule_delay_millis=500,
                    export_timeout_millis=500,
                )
            )
        self.tracer = self.tp.get_tracer("airsweeper.telemetry")
        self.log = logging.Logger("airsweeper.jobs", logging.INFO)  # noqa: LOG001 - never forward unrelated logs
        self.log.propagate = False
        self.log.addHandler(_Bridge(self.lp.get_logger("airsweeper.telemetry")))
        readers = []
        if "metrics" in signals:
            readers.append(
                PeriodicExportingMetricReader(
                    OTLPMetricExporter(timeout=0.25),
                    export_interval_millis=math.inf,
                )
            )
        self.mp = MeterProvider(resource=resource, metric_readers=readers, shutdown_on_exit=False)
        meter = self.mp.get_meter("airsweeper.telemetry")
        self.gauges = {
            k: meter.create_gauge("radio.job." + name, unit=unit)
            for k, (name, unit) in _GAUGES.items()
        }
        self.duration = meter.create_histogram(
            "radio.job.stage.duration",
            unit="s",
            explicit_bucket_boundaries_advisory=(
                0.001,
                0.01,
                0.1,
                0.5,
                1,
                5,
                10,
                30,
                60,
                120,
                300,
                600,
                1200,
            ),
        )
        self.outcomes = meter.create_counter("radio.job.reader.calls", unit="{call}")
        self.age = meter.create_gauge("radio.job.reader.elapsed", unit="s")
        self.previous_readers = set()
        self.worker_progress = meter.create_gauge("radio.job.worker.last_progress", unit="s")
        self.worker_slots = set()
        self.child_calls = meter.create_counter("radio.job.child.calls", unit="{call}")
        self.child_time = meter.create_counter("radio.job.child.duration", unit="s")
        self.restarts = meter.create_counter("radio.job.child.restarts", unit="{restart}")
        self.results = meter.create_counter("radio.job.results", unit="{result}")
        self.checks = meter.create_counter("radio.job.checks", unit="{check}")
        self.errors = meter.create_counter("radio.job.errors", unit="{error}")
        self.rows = meter.create_counter("radio.job.rows", unit="{row}")

    def event(self, job, name, stamp, extra=None):
        level = {"failure": logging.ERROR, "retry": logging.WARNING, "slow": logging.WARNING}.get(
            name, logging.INFO
        )
        fields = {**self.labels, **job["attrs"], "radio.phase": job["phase"], **(extra or {})}
        self.log.log(
            level, name, extra={"when": stamp, "span_context": job["context"], "fields": fields}
        )

    def begin(self, stamp, key, span, attrs, kind, handle):
        from opentelemetry.context import Context

        job = {
            "span": span,
            "handle": handle,
            "kind": kind,
            "context": self.trace.set_span_in_context(span, Context()),
            "attrs": attrs,
            "phase": "queue",
            "intervals": {},
            "phase_start": stamp,
            "skipped": False,
            "start": stamp,
            "stages": Counter(),
            "rows": 0,
        }
        self.live[key] = job
        self.event(
            job,
            "start",
            stamp,
            {
                "radio.sdk.version": self.sdk_version,
                "radio.python.version": sys.version.split()[0],
                "radio.queue.capacity": 512,
            },
        )

    def consume(self, stamp, action, key, *args):
        if action == "start":
            # A full queue can lose a finish. Limit retained state independently.
            if len(self.live) >= 512:
                self.finish(
                    self.live.pop(next(iter(self.live))), stamp, _failure("Interrupted"), 0, False
                )
            self.begin(stamp, key, *args)
            return
        if action == "oldest":
            self.oldest = args[0]
            self.absolute["oldest"] = 0.0
            return
        if action == "update":
            # Harvest and backfill submit a fixed list at the start of each run.
            # Completing an item cannot reset the age of the remaining items.
            if "files_waiting" in args[0]:
                count = args[0]["files_waiting"]
                if not count:
                    self.oldest = None
                elif not self.absolute.get("files_waiting"):
                    self.oldest = stamp / 1e9
            self.absolute.update(args[0])
            if (idle := args[1]) is not None:
                for slot in self.worker_slots.union(idle):
                    # Zero retires a slot. A timestamp keeps ageing even if the parent stalls.
                    progress = max(0.0, stamp / 1e9 - idle[slot]) if slot in idle else 0.0
                    self.worker_progress.set(progress, {**self.labels, "radio.slot": slot})
                self.worker_slots = set(idle)
            return
        if key not in self.live:
            return
        job = self.live[key]
        if action == "phase":
            if args[0] != job["phase"]:
                self.interval(job, stamp)
                job["phase_start"] = stamp
                job["phase"] = args[0]
                self.event(job, "phase", stamp)
        elif action == "outcomes":
            for (decoder, outcome), count in args[0].items():
                labels = {**self.labels, "radio.decoder": decoder, "radio.outcome": outcome}
                self.outcomes.add(count, labels, context=job["context"])
                if outcome == "error":
                    self.event(job, "reader_error", stamp, {**labels, "radio.calls": count})
        elif action == "log":
            if args[0] == "child" and "radio.command" in args[1]:
                fields = args[1]
                labels = {**self.labels, "radio.command": fields["radio.command"]}
                outcome = "ok" if fields.get("radio.exit_code") == 0 else "error"
                self.child_calls.add(
                    1, {**labels, "radio.outcome": outcome}, context=job["context"]
                )
                self.child_time.add(fields["radio.duration"], labels, context=job["context"])
                if fields.get("radio.restarted"):
                    self.restarts.add(1, labels, context=job["context"])
            if args[0] == "skip":
                job["skipped"] = True
                job["span"].set_attribute("radio.skipped", True)
            self.event(job, args[0], stamp, args[1])
        elif action == "rows":
            job["rows"] += args[0]
            self.rows.add(args[0], self.labels, context=job["context"])
        elif action == "stage":
            phase, seconds, decoder, passed, failed, version, build, results = args
            key = (phase, decoder, version, build)
            if results is not None:
                job["stages"][key, "results"] += results
            for metric, n in (
                ("duration", seconds),
                ("passed", passed),
                ("failed", failed),
                ("calls", 1),
            ):
                job["stages"][key, metric] += n
        elif action == "finish":
            self.finish(self.live.pop(key), stamp, *args)

    @staticmethod
    def interval(job, stamp):
        phase = job["phase"]
        first, _, elapsed = job["intervals"].get(phase, (job["phase_start"], stamp, 0))
        job["intervals"][phase] = (first, stamp, elapsed + stamp - job["phase_start"])

    def finish(self, job, stamp, error, seconds, reported):
        self.interval(job, stamp)
        span = job["span"]
        ctx = job["context"]
        totals = job["stages"]
        measured = {key[0] for key, _ in totals}
        for name, (_, _, elapsed) in job["intervals"].items():
            if name not in measured:
                totals[(name, "", None, None), "duration"] = elapsed / 1e9
                totals[(name, "", None, None), "calls"] = 1
        for key, metric in list(totals):
            phase, decoder, version, build = key
            if metric != "calls":
                continue
            duration = totals[key, "duration"]
            labels = {**self.labels, "radio.phase": phase}
            if decoder:
                labels["radio.decoder"] = decoder
            self.duration.record(duration, labels, context=ctx)
            attributes = {
                **labels,
                "radio.duration": duration,
                "radio.calls": totals[key, "calls"],
            }
            for outcome in ("passed", "failed"):
                n = totals[key, outcome]
                if decoder:
                    attributes["radio.checks." + outcome] = n
                    self.checks.add(n, {**labels, "radio.outcome": outcome}, context=ctx)
            if decoder:
                if version is not None:
                    attributes["radio.decoder.version"] = version
                if build:
                    attributes["radio.decoder.build"] = build
                if (key, "results") in totals:
                    n = totals[key, "results"]
                    attributes["radio.results"] = n
                    self.results.add(n, labels, context=ctx)
                if version is not None or build or (key, "results") in totals:
                    self.event(job, "reader", stamp, attributes)
            # Actual phase interval when known. A decoder total can span
            # several intervals so it is a summary, not a fabricated timeline.
            begin, end, _ = job["intervals"].get(phase, (stamp, stamp, 0))
            if decoder:
                begin = end = stamp
            summary = self.tracer.start_span(
                phase, context=ctx, attributes=attributes, start_time=begin
            )
            if error and phase == job["phase"]:
                summary.set_status(self.trace.StatusCode.ERROR)
                summary.set_attribute("error.type", error["exception.type"])
            summary.end(end_time=end)
            if duration >= 60:
                self.event(job, "slow", stamp, attributes)
        fields = {
            "radio.seconds": float(seconds),
            "radio.rows": job["rows"],
            "radio.elapsed": (stamp - job["start"]) / 1e9,
        }
        span.set_attributes(fields)
        if error:
            span.set_status(self.trace.StatusCode.ERROR)
            span.set_attribute("error.type", error["exception.type"])
            if not reported:
                self.errors.add(1, self.labels, context=ctx)
                span.add_event("exception", error, timestamp=stamp)
                self.event(job, "failure", stamp, error)
        elif job["kind"] == "recording" and not job["skipped"]:
            self.stats["files_done"] += 1
            self.stats["seconds_done"] += seconds
            self.event(job, "file_done", stamp, fields)
        self.event(job, "finish", stamp, fields)
        span.end(end_time=stamp)

    def measure(self, lost):
        now = time.time_ns()
        values = {
            **self.stats,
            **self.absolute,
            "lost": lost,
            "active": len(self.live),
            "heartbeat": now / 1e9,
        }
        if "files_waiting" in values or "oldest" in self.absolute:
            values["oldest"] = max(0.0, now / 1e9 - self.oldest) if self.oldest else 0.0
        values["elapsed"] = max(((now - j["start"]) / 1e9 for j in self.live.values()), default=0)
        # Workers never credit input seconds. Only report a measured rate.
        if self.stats["seconds_done"]:
            values.setdefault(
                "speed", self.stats["seconds_done"] / max(0.001, time.monotonic() - self.began)
            )
        with contextlib.suppress(OSError, IndexError, ValueError):
            values["memory"] = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf(
                "SC_PAGE_SIZE"
            )
        for k, v in values.items():
            self.gauges[k].set(v, self.labels)
        # A blocked read cannot enqueue an update. Sample its start time
        # from the exporter thread, resetting the live gauge on completion.
        if self.labels["radio.program"] == "radio-harvest":
            waits = [
                time.monotonic() - began
                for job in self.live.values()
                if (began := job["handle"].reading_since) is not None
            ]
            self.gauges["input_wait"].set(max(waits, default=0.0), self.labels)
        ages = {}
        for job in self.live.values():
            if running := job["handle"].running:
                decoder, began = running
                ages[decoder] = max(ages.get(decoder, 0), time.monotonic() - began)
        for decoder in self.previous_readers | ages.keys():
            self.age.set(ages.get(decoder, 0.0), {**self.labels, "radio.decoder": decoder})
        self.previous_readers = set(ages)
        active = Counter(j["phase"] for j in self.live.values()) or {"idle": 1}
        for phase in _PHASES:
            self.gauges["phase"].set(active.get(phase, 0), {**self.labels, "radio.phase": phase})
        for job in self.live.values():
            self.event(job, "progress", now, {"radio." + k: v for k, v in values.items()})
        self.mp.force_flush(timeout_millis=400)

    def close(self, lost):
        for job in self.live.values():
            self.finish(job, time.time_ns(), _failure("Interrupted"), 0, False)
        self.live.clear()
        # The batch processors drain their queues on shutdown. Only the
        # manually collected metrics reader needs an explicit final flush.
        self.measure(lost)
        self.tp.shutdown()
        self.lp.shutdown()
        self.mp.shutdown(timeout_millis=300)


def main():
    """Run one script or native program without forwarding command arguments or output."""
    import argparse
    import subprocess

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--service", default="radio-script")
    parser.add_argument("--instance", default="main")
    parser.add_argument("--recording", type=Path)
    parser.add_argument("--phase", type=_phase, choices=_PHASES, default="verify")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    cmd = args.command
    if cmd[:1] == ["--"]:
        cmd = cmd[1:]
    if not cmd:
        parser.error("give a command after --")
    init(args.service, instance=args.instance)
    task = start(args.recording, kind="recording" if args.recording else "command")
    task.phase(args.phase)
    begin = time.monotonic()
    try:
        # The child keeps the original stdin and stdout. Forward stderr as it arrives.
        with subprocess.Popen(cmd, stderr=subprocess.PIPE) as child:
            previous = signal.getsignal(signal.SIGTERM)

            def forward(sig, _frame):
                child.send_signal(sig)

            signal.signal(signal.SIGTERM, forward)
            excerpt = bytearray()
            try:
                assert child.stderr is not None
                while data := os.read(child.stderr.fileno(), 16384):
                    sys.stderr.buffer.write(data)
                    sys.stderr.buffer.flush()
                    excerpt.extend(data[: max(0, 128 - len(excerpt))])
                rc = child.wait()
            finally:
                signal.signal(signal.SIGTERM, previous)
        elapsed = time.monotonic() - begin
        task.child(cmd[0], elapsed, rc, bytes(excerpt))
        task.stage(args.phase, elapsed)
        task.finish(error="ExitCode" if rc else None)
        return rc if rc >= 0 else 128 - rc
    except BaseException as exc:
        task.finish(error=exc)
        raise
    finally:
        shutdown()


if __name__ == "__main__":
    sys.exit(main())
