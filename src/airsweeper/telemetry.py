"""Opt-in radio job telemetry. Install the otel extra and set an OTLP HTTP endpoint.

Call init in each process after spawning. Pass only job.token to other processes.
Jobs can overlap. The dispatch thread owns the SDK and all exporter work. No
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

_PHASES = (
    "idle",
    "queue",
    "record",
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
    "files_done": ("files.done", "{file}"),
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


class Job:
    """A recording or worker operation. Its token contains no recording metadata."""

    def __init__(self, owner=None, token=None):
        self._owner = owner
        self.token = token

    def _put(self, action, *args):
        if self.token and self._owner and self._owner.pid == os.getpid():
            self._owner.put(action, self.token["spanId"], *args)

    def phase(self, name):
        if name in _PHASES:
            self._put("phase", name)

    def stage(self, name, seconds, decoder=None, passed=0, failed=0):
        """Record aggregate seconds and check counts, never individual samples."""
        if self._owner and name in _PHASES and all(_number(v) for v in (seconds, passed, failed)):
            self._put(
                "stage",
                name,
                float(seconds),
                _decoder(decoder, self._owner.allowed) if decoder else "",
                int(passed),
                int(failed),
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

    def child(self, command, seconds, exit_code, stderr=b""):
        """Record only known program names and whole, known diagnostic lines."""
        if not self._owner or not _number(seconds) or not isinstance(exit_code, int):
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
            "airspy_rx",
            "lame",
        ):
            executable = "native"
        fields = {
            "radio.command": executable,
            "radio.duration": float(seconds),
            "radio.exit_code": exit_code,
        }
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
        and token.get("traceFlags", 1) in (0, 1)
    )


def start(recording=None, parent=None, *, kind="recording"):
    if kind not in ("command", "recording", "worker"):
        kind = "recording"
    owner = _run
    if owner and owner.pid == os.getpid() and not owner.closed:
        with contextlib.suppress(OSError, TypeError, ValueError):
            incoming = parent.copy() if parent and _valid(parent) else {}
            token = {
                "traceId": incoming.get("traceId") or os.urandom(16).hex(),
                "spanId": os.urandom(8).hex(),
                "traceFlags": incoming.get("traceFlags", 1),
            }
            name = os.path.basename(os.fspath(recording)) if recording else ""
            if not re.fullmatch(
                r"[a-zA-Z0-9_.-]{1,160}[.](?:sigmf-(?:meta|data)(?:[.]zst)?|iq|zst|wav|raw|bin)",
                name,
            ):
                name = ""
            if owner.put("start", token["spanId"], token.copy(), incoming, name, kind):
                return Job(owner, token)
    return Job()


def update(**gauges):
    """Absolute queue readings, including finish_time in Unix seconds."""
    if _run and _run.pid == os.getpid():
        _run.put("update", None, {k: v for k, v in gauges.items() if k in _GAUGES and _number(v)})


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
    base = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").rstrip("/")
    endpoints = {
        s: os.getenv(f"OTEL_EXPORTER_OTLP_{s.upper()}_ENDPOINT")
        or (base + "/v1/" + s if base else "")
        for s in _SIGNALS
    }
    if not any(endpoints.values()):
        return
    try:
        run = _Run(service, instance, source or __file__, endpoints)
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
    except _INIT_ERRORS:
        return


atexit.register(shutdown)


class _Run:
    def __init__(self, service, instance, source, endpoints):
        self.pid = os.getpid()
        self.closed = False
        self.ready = False
        self.lost = 0
        self.allowed = _DECODERS
        self.q = queue.Queue(512)
        self.thread = threading.Thread(
            target=self.dispatch,
            args=(service, instance, source, endpoints),
            daemon=True,
            name="radio-otel",
        )

    def put(self, *item):
        try:
            self.q.put_nowait((time.time_ns(), *item))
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
                    event = self.q.get(timeout=0.05)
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
    def __init__(self, service, instance, source, endpoints):
        from importlib.metadata import version

        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.logs import LoggerProvider
        from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

        class Reserved(RandomIdGenerator):
            # The caller can pass these IDs to a worker before the SDK finishes loading.
            pending = None

            def generate_span_id(self):
                return (
                    int(self.pending["spanId"], 16)
                    if self.pending
                    else int.from_bytes(os.urandom(8), "big") or 1
                )

            def generate_trace_id(self):
                return (
                    int(self.pending["traceId"], 16)
                    if self.pending
                    else int.from_bytes(os.urandom(16), "big") or 1
                )

        self.trace = trace
        self.ids = Reserved()
        self.live = {}
        self.stats = Counter(files_done=0, seconds_done=0)
        self.absolute = {}
        self.began = time.monotonic()
        self.sdk_version = version("opentelemetry-sdk")
        self.labels = {"radio.program": service, "radio.role": instance}
        with (Path(source) if Path(source).is_file() else Path(__file__)).open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()[:12]
        resource = Resource(
            {
                "service.name": service,
                "service.namespace": "airsweeper",
                "service.version": digest,
                "service.instance.id": _instance(instance),
            }
        )
        self.tp = TracerProvider(resource=resource, id_generator=self.ids, shutdown_on_exit=False)
        self.lp = LoggerProvider(resource=resource, shutdown_on_exit=False)
        if endpoints["traces"]:
            self.tp.add_span_processor(
                BatchSpanProcessor(
                    OTLPSpanExporter(endpoint=endpoints["traces"], timeout=0.25),
                    max_queue_size=512,
                    max_export_batch_size=128,
                    schedule_delay_millis=500,
                    export_timeout_millis=500,
                )
            )
        if endpoints["logs"]:
            self.lp.add_log_record_processor(
                BatchLogRecordProcessor(
                    OTLPLogExporter(endpoint=endpoints["logs"], timeout=0.25),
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
        if endpoints["metrics"]:
            readers.append(
                PeriodicExportingMetricReader(
                    OTLPMetricExporter(endpoint=endpoints["metrics"], timeout=0.25),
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

    def begin(self, stamp, key, token, parent, filename, kind):
        from opentelemetry.context import Context

        t = self.trace
        ctx = Context()
        links = []
        if parent:
            remote = t.SpanContext(
                int(parent["traceId"], 16),
                int(parent["spanId"], 16),
                True,
                t.TraceFlags(token["traceFlags"]),
            )
            ctx = t.set_span_in_context(t.NonRecordingSpan(remote), ctx)
            links = [t.Link(remote)]
        attrs = {"radio.recording": filename} if filename else {}
        self.ids.pending = token
        try:
            span = self.tracer.start_span(
                kind,
                context=ctx,
                links=links,
                start_time=stamp,
                attributes=attrs,
            )
        finally:
            self.ids.pending = None
        job = {
            "span": span,
            "kind": kind,
            "context": t.set_span_in_context(span, ctx),
            "attrs": attrs,
            "phase": "queue",
            "intervals": {},
            "phase_start": None,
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
        if action == "update":
            self.absolute.update(args[0])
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
        elif action == "log":
            if args[0] == "skip":
                job["skipped"] = True
                job["span"].set_attribute("radio.skipped", True)
            self.event(job, args[0], stamp, args[1])
        elif action == "rows":
            job["rows"] += args[0]
            self.rows.add(args[0], self.labels, context=job["context"])
        elif action == "stage":
            phase, seconds, decoder, passed, failed = args
            for metric, n in (
                ("duration", seconds),
                ("passed", passed),
                ("failed", failed),
                ("calls", 1),
            ):
                job["stages"][phase, decoder, metric] += n
        elif action == "finish":
            self.finish(self.live.pop(key), stamp, *args)

    @staticmethod
    def interval(job, stamp):
        if job["phase_start"] is None:
            return
        phase = job["phase"]
        first, _, elapsed = job["intervals"].get(phase, (job["phase_start"], stamp, 0))
        job["intervals"][phase] = (first, stamp, elapsed + stamp - job["phase_start"])

    def finish(self, job, stamp, error, seconds, reported):
        self.interval(job, stamp)
        span = job["span"]
        ctx = job["context"]
        totals = job["stages"]
        measured = {phase for phase, _, _ in totals}
        for name, (_, _, elapsed) in job["intervals"].items():
            if name not in measured:
                totals[name, "", "duration"] = elapsed / 1e9
                totals[name, "", "calls"] = 1
        for phase, decoder, metric in list(totals):
            if metric != "calls":
                continue
            duration = totals[phase, decoder, "duration"]
            labels = {**self.labels, "radio.phase": phase}
            if decoder:
                labels["radio.decoder"] = decoder
            self.duration.record(duration, labels, context=ctx)
            attributes = {
                **labels,
                "radio.duration": duration,
                "radio.calls": totals[phase, decoder, "calls"],
            }
            for outcome in ("passed", "failed"):
                n = totals[phase, decoder, outcome]
                if decoder:
                    attributes["radio.checks." + outcome] = n
                    self.checks.add(n, {**labels, "radio.outcome": outcome}, context=ctx)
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
        values["elapsed"] = max(((now - j["start"]) / 1e9 for j in self.live.values()), default=0)
        values.setdefault(
            "speed", self.stats["seconds_done"] / max(0.001, time.monotonic() - self.began)
        )
        with contextlib.suppress(OSError, IndexError, ValueError):
            values["memory"] = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf(
                "SC_PAGE_SIZE"
            )
        for k, v in values.items():
            self.gauges[k].set(v, self.labels)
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
        self.tp.force_flush(timeout_millis=300)
        self.lp.force_flush(timeout_millis=300)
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
    parser.add_argument("--phase", choices=_PHASES, default="verify")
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
