"""Apply selected channel detectors. Keep private output separate from telemetry."""

from __future__ import annotations

import hashlib
import inspect
import json
import multiprocessing as mp
import os
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from functools import cache
from importlib import import_module
from pathlib import Path

from airsweeper import diagnostics, listen_fields, telemetry
from airsweeper.channel import Channel
from airsweeper.detectors import detectors, missing_programs
from airsweeper.detectors.base import ChannelDetector, Context
from airsweeper.model import Certainty, Evidence
from airsweeper.naming import check
from airsweeper.sigmf import Meta, RecordingError
from airsweeper.taxonomy import load

from . import amateur, amateur_policy, checkpoint, events, progress, satellite, signalling, slices
from . import calls as assembly
from .stream import IQ, Tuning, windows


def packet_modules() -> dict[str, str]:
    mapping = dict(getattr(listen_fields, "PACKET_READERS", {}))
    # A standalone packet module can land before the combined reader registry.
    for module in (
        "listen_pulses",
        "listen_srd",
        "listen_sensors",
        "listen_meters",
        "listen_home",
        "listen_mesh",
    ):
        if module in mapping.values():
            continue
        target = "airsweeper." + module
        try:
            installed = import_module(target)
        except ModuleNotFoundError as exc:
            if exc.name != target:
                raise
            continue
        for mode in vars(installed)["MODES"]:
            mapping.setdefault(mode, module)
    mapping.update(
        dmr="listen_dmr", pocsag="listen_paging", flex="listen_paging", dcs="listen_squelch"
    )
    return mapping


MODULES = packet_modules()
PACKETS = {"mpt", "telemetry-4fsk", "packet-pocsag", "packet-flex", "packet-dmr"} | {
    f"packet-{name}" for name in set(MODULES) | set(getattr(listen_fields, "PACKET_MODES", ()))
}
AUDIO = amateur.CALLS | {"aprs"}
DECLARED = {f"metadata-{name}" for name in events.METADATA}
SIGNALLING = {
    "fusion-data",
    "tetra-bsch",
    "dstar-data",
    "m17-data",
    "p25-data",
    "smartnet",
    "edacs",
    "dpmr-data",
    "nxdn-data",
}
EXTRA = (
    set(signalling.MODULES)
    | PACKETS
    | DECLARED
    | {"observe"}
    | {f"listen-{mode}" for mode in AUDIO | SIGNALLING | amateur.AMATEUR}
)


@cache
def registry() -> dict[str, ChannelDetector]:
    return {d.name: d for d in detectors() if d.scope == "channel"}


def reader_version(name: str) -> int:
    """Older installations can have only the narrow reader in listen_fields."""
    if name not in EXTRA:
        return registry()[name].version
    if name.startswith("listen-") and name[7:] in amateur.AMATEUR:
        return import_module("airsweeper.listen_amateur").VERSION
    module = "listen_mpt" if name == "mpt" else MODULES.get(name.removeprefix("packet-"))
    if module and name in PACKETS:
        target = "airsweeper." + module
        try:
            return int(getattr(import_module(target), "VERSION", 1))
        except ModuleNotFoundError as exc:
            if exc.name != target:
                raise
    return 1


@dataclass(frozen=True)
class ReaderContext:
    """Time in seconds needed by both the streaming and saved-cut paths."""

    before: int = 0
    ahead: float = 0
    packet_history: type | None = None
    adjacent: bool = False

    @property
    def owns_overlap(self) -> bool:
        return bool(self.before and self.ahead)


def reader_context(name: str) -> ReaderContext:
    if name.startswith("listen-"):
        mode = name[7:]
        return ReaderContext(
            amateur.HISTORY.get(mode, 0),
            amateur.RIGHT.get(mode, 0),
            adjacent=mode in amateur.CALLS,
        )
    if name == "packet-dmr":
        from airsweeper.listen_dmr import DATA_LOOKAHEAD

        return ReaderContext(1, DATA_LOOKAHEAD, events.DmrJoin)
    if ahead := events.LONG_PACKET_LOOKAHEAD.get(name):
        # The planner loads whole cuts; the join keeps only its short lead.
        return ReaderContext(1, ahead, events.LongPacketJoin)
    if name in ("packet-pocsag", "packet-flex"):
        seconds = events.PageJoin.HISTORY_SECONDS
        return ReaderContext(seconds, seconds, events.PageJoin)
    if name in ("packet-dme", "packet-nav-ident"):
        module = import_module("airsweeper." + MODULES[name[7:]])
        return ReaderContext(module.HISTORY_SECONDS, packet_history=module.History)
    return ReaderContext()


@cache
def build(name: str) -> str:
    from airsweeper import listen

    files = [
        Path(__file__),
        Path(events.__file__),
        Path(slices.__file__),
        Path(__file__).with_name("stream.py"),
    ]
    if name in signalling.MODULES:
        files.extend([Path(signalling.__file__), Path(signalling.MODULES[name].__file__)])
    elif name in PACKETS:
        files.append(Path(listen_fields.__file__))
        if name[7:] in satellite.RATES:
            files.append(Path(satellite.__file__))
            if name == "packet-iridium":
                files.append(Path(listen_fields.__file__).with_name("listen_itl.py"))
            if manifest := os.getenv("AIRSWEEPER_PASSES"):
                files.append(Path(manifest))
        if name == "mpt":
            companion = Path(listen_fields.__file__).with_name("listen_mpt.py")
            if companion.is_file():
                files.append(companion)
        if name in {
            "packet-pocsag",
            "packet-flex",
            "packet-x3d",
            "packet-toyota-tpms",
            "packet-e9ca",
        }:
            files.append(Path(listen_fields.__file__).with_name("listen_bursts.py"))
        if name.startswith("packet-"):
            module = Path(listen_fields.__file__).with_name(
                MODULES.get(name[7:], "listen_fields") + ".py"
            )
            if module.is_file():
                files.append(module)
        if name in {"packet-repeated-ppm", "packet-fsk-30000"}:
            files.append(Path(listen_fields.__file__).parent / "detectors" / "burst_formats.py")
        elif name == "packet-fsk-2504":
            files.append(Path(listen_fields.__file__).parent / "detectors" / "srd.py")
    elif name.startswith("listen-"):
        files.extend(sorted(Path(listen.__file__).parent.glob("*.py")))
        if name[7:] in amateur.AMATEUR:
            files.extend(
                (
                    Path(amateur.__file__),
                    Path(amateur_policy.__file__),
                    Path(listen_fields.__file__).with_name("listen_amateur.py"),
                )
            )
        if name in {"listen-cw", "listen-cw-fm", "listen-rtty", "listen-psk31"}:
            files.append(Path(listen_fields.__file__).parent / "detectors" / "amateur.py")
        if name[7:] in amateur.CALLS:
            files.extend((Path(amateur.__file__), Path(assembly.__file__)))
        if name in {"listen-dmr", "listen-auto"}:
            files.append(Path(listen_fields.__file__).with_name("listen_dmr.py"))
    elif name != "observe" and name not in DECLARED:
        files.append(Path(inspect.getfile(registry()[name].examine)))
    if name in {"psk31", "listen-psk31"}:
        files.append(Path(listen_fields.__file__).with_name("varicode.py"))
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.read_bytes())
    return digest.hexdigest()


@dataclass(frozen=True)
class Request:
    tuning: Tuning
    decoder: str
    version: int
    reason: str | None = None


@dataclass(frozen=True)
class Work:
    path: Path
    meta: Meta
    requests: tuple[Request, ...]
    audit: int
    gated: bool
    folder: Path
    retain: bool
    saved: tuple[dict, ...] = ()
    stamp: str = ""
    cache_types: tuple[str, ...] = ()
    cache_limit: int = 0
    replaced: bool = False
    protected: tuple[tuple[int, int, int, int], ...] = ()
    # Construct inside the worker. A saved window has no full-band source.
    observer: Callable[[Path, Meta], AbstractContextManager[Callable[[IQ], None]]] | None = None
    checkpoint: bool = False
    gate_sensors: bool = False
    raise_scan_errors: bool = False


@dataclass
class Result:
    state: str = "skipped"
    sampled: bool = False
    visits: int = 0
    peak_db: float = -100
    certainty: Certainty = Certainty.UNKNOWN
    checked_words: int = 0
    frames: int = 0
    failures: int | None = None
    protocol: str = ""
    output: list[events.Event] = field(default_factory=list)
    cuts: list[dict] = field(default_factory=list)
    restrictions: list[tuple[int, int]] = field(default_factory=list)
    attempts: list[tuple[int, int, str | None, str]] = field(default_factory=list)
    rejections: Counter[str] = field(default_factory=Counter)

    def distinct_packets(self, rate: int) -> None:
        """A reader can return the same checked frame in two overlapping cuts."""
        last = {}
        unique = []
        # A stored observation shared by two windows carries the later
        # window's level and timing. Keep the same owner on direct reads.
        for kind, row in reversed(self.output):
            frame = row.get("decoded", {}).get("frame_hex")
            if frame and row.get("passed"):
                offset = row["sample_offset"]
                if frame in last and abs(offset - last[frame]) < rate / 1000:
                    self.frames -= 1
                    continue
                last[frame] = offset
            unique.append((kind, row))
        self.output = unique[::-1]

    def add(self, evidence: Evidence) -> None:
        self.state = "found"
        # Overlapping windows can describe the same frame. Keep a lower
        # bound for the strongest type, never an inflated sum.
        if evidence.certainty > self.certainty or not self.protocol:
            self.protocol = evidence.type
            self.certainty = evidence.certainty
            self.checked_words = self.frames = 0
        if evidence.type == self.protocol and evidence.certainty == self.certainty:
            for attribute in ("checked_words", "frames"):
                value = evidence.facts.get(attribute)
                if isinstance(value, int):
                    setattr(self, attribute, max(getattr(self, attribute), value))


type Errors = dict[Request, str]
type Results = dict[tuple[Request, int], Result]


_clock = None


def completed(*, window: bool = True) -> None:
    """Report a finished window or input block. A running thread alone is insufficient."""
    if _clock is not None:
        _clock[0] = progress.now()
        if window:
            _clock[1] += 1


def init_worker(clock=None) -> None:
    global _clock
    _clock = clock
    role = mp.current_process().name.rsplit("-", 1)[-1]
    telemetry.init(
        "radio-harvest",
        instance=f"worker-{role}",
        source=__file__,
        decoders=set(registry()) | EXTRA,
    )


def sampled(work: Work, tune: Tuning, minute: int) -> bool:
    """Draw once per channel and minute so all applicable decoders see the same sample."""
    key = f"{work.path}:{tune.centre}:{tune.width}:{minute}".encode()
    return int.from_bytes(hashlib.sha256(key).digest()[:8]) * 100 < work.audit * 2**64


def reader_minimum_rate(name: str, original_rate: int) -> int:
    """The rate needed by the reader in addition to its requested passband."""
    if name in {"packet-dme", "gen2-query"}:
        return 2_000_000
    if name == "dvbt-tps":
        return original_rate
    return satellite.RATES.get(name[7:], 0)


def source(work: Work, tunings: set[Tuning], on_bytes, on_disk, job=None):
    if not work.saved:
        minimum: dict[Tuning, int] = {}
        for req in work.requests:
            if rate := reader_minimum_rate(req.decoder, work.meta.rate_hz):
                minimum[req.tuning] = max(minimum.get(req.tuning, 0), rate)
        with work.observer(work.path, work.meta) if work.observer else nullcontext() as observe:

            def observed(block):
                assert observe is not None
                observe(block)
                completed(window=False)

            yield from windows(
                work.path,
                work.meta,
                tunings,
                on_bytes,
                minimum=minimum,
                on_disk=on_disk,
                on_iq=observed if observe is not None else None,
                job=job,
            )
        return
    from contextlib import closing

    with closing(slices.ReplayReads()) as replay:
        for saved in work.saved:
            tune = Tuning(saved["hz"], saved["width"])
            if tune in tunings:
                with job.input_read() if job is not None else nullcontext():
                    if "source_path" in saved:
                        restored = slices.recut(Path(saved["source_path"]), saved, replay)
                    else:
                        restored = events.restore(work.folder, saved)
                yield (
                    int(saved["start"] // 60),
                    tune,
                    restored,
                    round(saved["stop"] * work.meta.rate_hz),
                )


SENSOR = events.SENSOR


def _active(channel: Channel) -> bool:
    candidate = channel.candidate
    return candidate.snr_db >= 4 or candidate.peak_db >= 8


def _sensor_active(channel: Channel) -> bool:
    # A weak packet can occupy only one peak step. A short cut may
    # contain no idle samples at all, so always read it in full.
    return channel.seconds < 0.1 or channel.candidate.peak_db >= 3


def _restricted(tune, protected):
    return any(2 * abs(tune.centre - hz) < width + tune.width for hz, width in protected)


def _sensor_windows(stream, work, by_tune, protected, pool, width, errors, job):
    """Run external readers ahead of the writer, preserving bank order."""
    eligible = {
        tune
        for tune, requests in by_tune.items()
        if pool is not None and len(requests) == 1 and requests[0].decoder == SENSOR
    }

    def packets(channel, extra):
        token = diagnostics.reader_job.set(job)
        try:
            return events.packets(work.meta, channel, SENSOR, work.retain, extra=extra)
        finally:
            diagnostics.reader_job.reset(token)

    pending = deque()
    for frame, extra in stream:
        minute, tune, channel, _ = frame
        # A preceding wide classifier may just have restricted this band.
        if (
            tune not in eligible
            or by_tune[tune][0] in errors
            or _restricted(tune, protected)
            or (
                work.gate_sensors
                and not _sensor_active(channel)
                and not sampled(work, tune, minute)
            )
        ):
            while pending:
                yield pending.popleft()
            yield frame, extra, None, None
            continue
        # Quantisation replaces IQ. The reader and any retained cut must
        # both see this version, even on a checkpoint hit.
        encoded = slices.quantise(channel) if work.retain else None
        task = checkpoint.submit(pool, packets, channel, extra)
        pending.append((frame, extra, encoded, task))
        if len(pending) == width:
            yield pending.popleft()
    yield from pending


def scan(work: Work, parent: dict | None) -> tuple[Results, Errors, float, str | None]:
    # A narrow reader can finish before the wide classifier. Publish
    # nothing from an overlapping passband before the entire input is done.
    width = int(os.environ.get("AIRSWEEPER_SENSOR_WORKERS", "1"))
    if not 1 <= width <= 8:
        raise ValueError("expected 1 to 8 sensor workers per recording")
    parallel = (
        width > 1
        and not work.saved
        and not work.gated
        and sum(req.decoder == SENSOR for req in work.requests) > 1
    )
    with (
        checkpoint.staging(work) as staging,
        ThreadPoolExecutor(max_workers=width) if parallel else nullcontext() as pool,
    ):
        rows, errors, elapsed, digest = _scan(work, parent, staging, pool, width)
        blocked = {(hz, width) for hz, width, _, _ in work.protected}
        for (request, _), row in rows.items():
            if row.restrictions:
                blocked.add((request.tuning.centre, request.tuning.width))
        for request in errors:
            if recogniser(request.decoder):
                blocked.add((request.tuning.centre, request.tuning.width))
        private: dict[int, set[Tuning]] = defaultdict(set)
        for (request, minute), row in rows.items():
            for kind, item in row.output:
                if kind == "calls" and (item.get("metadata_only") or item.get("encrypted")):
                    end = item["sample_offset"] + item.get("length_samples", 0)
                    for m in range(minute, 1 + end // (60 * work.meta.rate_hz)):
                        private[m].add(request.tuning)
        for (request, minute), row in rows.items():
            tune = request.tuning
            if any(2 * abs(tune.centre - hz) < width + tune.width for hz, width in blocked):
                row.cuts.clear()
                row.output = [
                    (kind, item)
                    for kind, item in row.output
                    if kind == "observations" and item.get("metadata_only")
                ]
                if not row.restrictions:
                    row.state = "skipped"
                    row.visits = row.frames = row.checked_words = 0
                    row.certainty = Certainty.UNKNOWN
                    row.protocol = ""
                    row.failures = None
                    row.rejections.clear()
                    row.attempts = [
                        (first, stop, None, "skipped") for first, stop, *_ in row.attempts
                    ]
                continue
            # A second reader on the same passband must not publish the
            # sample cache for an encrypted or metadata-only call.
            if any(
                2 * abs(tune.centre - other.centre) < tune.width + other.width
                for other in private.get(minute, ())
            ):
                for cut in row.cuts:
                    cut.pop("sigmf", None)
                    cut["index_only"] = True
            for kind, item in row.output:
                if kind == "calls" and item.get("file"):
                    publish(staging, work.folder, "audio", item["file"])
                elif kind in {"messages", "observations"} and events.picture_mode(
                    request.decoder.removeprefix("listen-")
                ):
                    pic = item.get("decoded", {})
                    if pic.get("file"):
                        publish(staging, work.folder, "audio", pic["file"])
            for cut in row.cuts:
                if cut.get("sigmf"):
                    publish_pair(staging, work, cut)
        return rows, errors, elapsed, digest


def publish_pair(staging: Path, work: Work, cut: dict) -> None:
    import fcntl

    # A per-worker temporary folder can fit its budget while the shared
    # cache cannot. Recheck the combined limit under the publication lock.
    names = [cut["name"] + suffix for suffix in (".sigmf-meta", ".sigmf-data.zst")]
    folder = work.folder / "intervals"
    with (work.folder / "intervals.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        used = sum(
            p.stat().st_size for p in folder.glob("*") if p.is_file() and p.name not in names
        )
        needed = sum((staging / "intervals" / n).stat().st_size for n in names)
        if used + needed > work.cache_limit:
            cut.pop("sigmf", None)
            cut["index_only"] = True
            return
        for name in names:
            publish(staging, work.folder, "intervals", name)


def recogniser(name: str) -> bool:
    return (
        name == "dvbt-tps"
        or name in DECLARED
        or bool(set(getattr(registry().get(name), "types", ())) & events.METADATA)
    )


def publish(staging: Path, folder: Path, group: str, name: str) -> None:
    target = folder / group / name
    target.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        os.link(staging / group / name, target)
    except FileExistsError:
        if (
            target.is_symlink()
            or not target.is_file()
            or not target.stat().st_size
            or (
                target.suffix == ".ppm"
                and target.read_bytes() != (staging / group / name).read_bytes()
            )
        ):
            raise ValueError("invalid retained file") from None


def _scan(
    work: Work, parent: dict | None, staging: Path, pool, width: int
) -> tuple[Results, Errors, float, str | None]:
    job = telemetry.start(parent=parent, kind="worker")
    rows: Results = {}
    errors: Errors = {}
    elapsed = 0.0
    transform = 0.0
    timings: dict[str, float] = defaultdict(float)
    good: Counter[str] = Counter()
    bad: Counter[str] = Counter()
    returned: Counter[str] = Counter()
    try:
        taxonomy = load()
        readers = registry()
        by_tune: dict[Tuning, list[Request]] = {}
        key_histories: dict[Tuning, signalling.KeyHistory] = defaultdict(signalling.KeyHistory)
        for request in work.requests:
            if request.decoder not in EXTRA and missing_programs(readers[request.decoder]):
                job.outcome(request.decoder, 0, failed=True)
                errors[request] = "MissingTool"
                continue
            by_tune.setdefault(request.tuning, []).append(request)
        if not by_tune:
            raise FileNotFoundError("missing detector tool")
        job.phase("load")
        meta = work.meta
        started = time.monotonic()
        checksum = None
        if work.saved:
            checksum = work.saved[0].get("checksum")
        elif work.retain:
            checksum = json.loads(work.path.read_bytes())["global"].get("core:sha512")
        digest = hashlib.sha256() if work.retain and not checksum and not work.saved else None
        protected = {(hz, width) for hz, width, _, _ in work.protected}
        protected.update(
            (r.tuning.centre, r.tuning.width)
            for r in work.requests
            if r.decoder in DECLARED or r.decoder == "dvbt-tps"
        )
        disk = hashlib.sha256() if work.retain and not work.saved else None
        retained = {(c["hz"], c["width"], c["start"]): c for c in work.saved}
        histories = {}
        sensor_history: dict[Request, events.SensorOverlap] = defaultdict(events.SensorOverlap)
        frames_before = {}
        future = {}
        long_future = {}
        calls = set()
        for req in work.requests:
            ctx = reader_context(req.decoder)
            if ctx.packet_history is not None:
                histories[req] = ctx.packet_history()
            elif ctx.before:
                frames_before[req] = amateur.FrameHistory(ctx.before, adjacent=ctx.adjacent)
            if ctx.adjacent:
                calls.add(req.tuning)
            if ctx.ahead:
                needs = long_future if ctx.packet_history is events.LongPacketJoin else future
                needs[req.tuning] = max(needs.get(req.tuning, 0.0), ctx.ahead)
        job.phase("process")
        tracks = {
            req: [satellite.Track(link, staging) for link in links]
            for req, links in satellite.routes(work).items()
        }

        # A pass can need neighbouring cuts that backfill did not select.
        # Only publish packets that belong to requested samples.
        owned = (
            [
                (round(c["start"] * meta.rate_hz), round(c["stop"] * meta.rate_hz))
                for c in work.saved
                if not c.get("warm_up")
            ]
            if tracks and any(c.get("warm_up") for c in work.saved)
            else None
        )

        def follow(req, segments):
            name = req.decoder
            starts = []
            for cut, raw in segments:
                out = events.packet_events(meta, cut, name, work.retain, raw)
                if owned is not None:
                    out = [
                        (k, v) for k, v in out if any(a <= v["sample_offset"] < b for a, b in owned)
                    ]
                job.outcome(name, len(out))
                if not out:
                    continue
                span = cut.times[0]
                first_sample = round(span.start * meta.rate_hz)
                stop_sample = round(span.stop * meta.rate_hz)
                starts.append(first_sample)
                result = rows[req, int(span.start // 60)]
                result.state = "found"
                result.protocol = name[7:]
                result.frames += len(out)
                result.certainty = max(
                    result.certainty,
                    Certainty.DECODED
                    if any(kind != "observations" for kind, _ in out)
                    else Certainty.MEASURED,
                )
                result.attempts = [
                    (a, b, c, "found" if a <= first_sample < b else state)
                    for a, b, c, state in result.attempts
                ]
                if work.retain:
                    events.annotate(
                        out, cut, name, build(name), first_sample, stop_sample, meta.rate_hz
                    )
                    result.output.extend(out)
            return starts

        frames = source(
            work,
            set(by_tune),
            digest.update if digest else None,
            disk.update if disk else None,
            job,
        )
        joins = {
            r: assembly.Calls(meta, staging)
            for r in work.requests
            if r.decoder.startswith("listen-") and r.decoder[7:] in amateur.CALLS
        }
        targets = {int(c["start"] // 60) for c in work.saved if not c.get("warm_up")}
        needed = future | {
            tune: max(seconds, future.get(tune, 0.0)) for tune, seconds in long_future.items()
        }
        stream = amateur.extended(frames, needed, calls, staging)
        for (minute, tune, channel, stop), extra, raw, task in _sensor_windows(
            stream, work, by_tune, protected, pool, width, errors, job
        ):
            long_extra = extra
            if tune in long_future:
                extra = amateur.limit_context(
                    channel, extra, amateur.lookahead(channel, future.get(tune, 0.0), tune in calls)
                )
            widened = {
                req: frames_before[req].feed(channel, extra)
                for req in by_tune[tune]
                if req in frames_before
            }
            candidate = channel.candidate
            elapsed = elapsed + channel.seconds if work.saved else max(elapsed, stop / meta.rate_hz)
            transform += time.monotonic() - started
            active = _active(channel)
            forced = not work.gated or active or bool(work.saved)
            first = round(channel.times[0].start * meta.rate_hz)
            saved = retained.get((tune.centre, tune.width, channel.times[0].start))
            if (
                saved
                and saved.get("warm_up")
                and targets
                and minute > max(targets)
                and len(joins) == len(work.requests)
                and not any(c.open for c in joins.values())
            ):
                break
            # Keep pre-correction IQ so a revised pass can be replayed.
            passes = [
                track.link
                for req in by_tune[tune]
                for track in tracks.get(req, ())
                if track.link["start"] < stop / meta.rate_hz
                and track.link["end"] > channel.times[0].start
            ]
            encoded = raw
            if (
                task is None
                and work.retain
                and not work.saved
                and (forced or passes or sampled(work, tune, minute))
                and not any(r.decoder == "dvbt-tps" for r in by_tune[tune])
            ):
                encoded = slices.quantise(channel)
            reported = set()
            audit = sampled(work, tune, minute)
            context = Context(meta.centre_hz, meta.rate_hz, meta.seconds or elapsed)
            # Identify services with no retention before running any audio or
            # general observation reader on the same passband.
            restricted = _restricted(tune, protected)
            metadata_only = False
            for request in sorted(by_tune[tune], key=lambda r: not recogniser(r.decoder)):
                if request in errors:
                    continue
                packet_history = histories.get(request)
                if isinstance(packet_history, events.LongPacketJoin):
                    packet_history.feed(channel)
                    # Sigfox also needs the preceding cut's onset estimate.
                    if saved and saved.get("warm_up") and request.decoder != "packet-sigfox":
                        continue
                row = rows.setdefault((request, minute), Result(sampled=audit))
                row.peak_db = max(row.peak_db, candidate.peak_db)
                if forced:
                    row.sampled = False
                if request.decoder in DECLARED:
                    mode = request.decoder.removeprefix("metadata-")
                    evidence = Evidence(mode, Certainty.MEASURED)
                    row.add(evidence)
                    row.restrictions.append((0, 2**63 - 1))
                    row.visits += 1
                    if work.retain:
                        item = events.metadata(meta, channel, request.decoder, evidence)
                        item[1]["classification"] = "declared"
                        events.annotate(
                            [item],
                            channel,
                            request.decoder,
                            build(request.decoder),
                            first,
                            stop,
                            meta.rate_hz,
                        )
                        row.output.append(item)
                        row.attempts.append((first, stop, None, "found"))
                    continue
                if (
                    metadata_only
                    or (restricted and not recogniser(request.decoder))
                    or (
                        work.gate_sensors
                        and request.decoder == SENSOR
                        and not (audit or work.saved or _sensor_active(channel))
                    )
                    or (
                        not (forced or audit)
                        and request.decoder != "dvbt-tps"
                        and request not in tracks
                    )
                ):
                    sensor_history.pop(request, None)
                    row.attempts.append((first, stop, None, "skipped"))
                    continue
                if not row.visits:
                    row.state = "empty"
                row.visits += 1
                name = request.decoder
                before = time.monotonic()
                try:
                    out = []
                    best = None
                    tracked_hit = False
                    with job.reader(name):
                        if request in tracks:
                            row.sampled = False
                            for track in tracks[request]:
                                starts = follow(request, track.feed(channel))
                                tracked_hit |= any(first <= a < stop for a in starts)
                        elif name in signalling.MODULES:
                            if name == "dvbt-tps":
                                metadata_only = True
                                row.restrictions.append((0, 2**63 - 1))
                            history = key_histories[tune] if name == "carrier-keying" else None
                            item, count = signalling.observation(meta, channel, name, history)
                            row.add(
                                Evidence(
                                    item[1]["mode"],
                                    Certainty.DECODED if count else Certainty.MEASURED,
                                    facts={"checked_words": count, "frames": count},
                                )
                            )
                            out.append(item)
                        elif name in PACKETS:
                            out, counts = (
                                task.result()
                                if task is not None
                                else events.packets(
                                    meta,
                                    channel,
                                    name,
                                    work.retain,
                                    history=packet_history,
                                    extra=long_extra
                                    if isinstance(packet_history, events.LongPacketJoin)
                                    else extra,
                                )
                            )
                            # DMR warm-up cuts supply context, not independent checks.
                            if counts is not None and not (
                                name == "packet-dmr" and saved and saved.get("warm_up")
                            ):
                                row.checked_words += counts[0]
                                row.failures = (row.failures or 0) + counts[1]
                        elif name.startswith("listen-"):
                            mode = name[7:]
                            if mode in amateur.AMATEUR:
                                if saved and saved.get("warm_up"):
                                    continue
                                selected = channel
                                own = first
                                if request in widened:
                                    starts, selected = widened[request]
                                    own = round(starts * meta.rate_hz)
                                elif mode in amateur.FUTURE:
                                    selected = amateur.slots(
                                        extra, meta.start, mode, stop / meta.rate_hz
                                    )
                                if selected is None:
                                    rejected = "incomplete-slot"
                                else:
                                    out, rejected = amateur_policy.screen(
                                        mode,
                                        tune.centre,
                                        request.reason,
                                        selected,
                                        lambda part, mode=mode: events.voice(
                                            meta, part, mode, staging, work.path
                                        ),
                                    )
                                    out = [
                                        event
                                        for event in out
                                        if own <= event[1]["sample_offset"] < stop
                                    ]
                                if rejected:
                                    row.rejections[rejected] += 1
                                    if row.visits == sum(row.rejections.values()):
                                        row.state = "rejected"
                                    row.attempts.append((first, stop, None, "rejected"))
                                    timings[name] += time.monotonic() - before
                                    continue
                                if row.state == "rejected":
                                    row.state = "empty"
                            elif mode in amateur.CALLS:
                                if saved and request in joins:
                                    joins[request].owned = not saved.get("warm_up")
                                if (
                                    saved
                                    and saved.get("warm_up")
                                    and (
                                        request not in joins
                                        or (not joins[request].open and minute not in targets)
                                    )
                                ):
                                    continue
                                starts, aligned = widened[request]
                                own = round(starts * meta.rate_hz)
                                if aligned is not None:
                                    out = events.call_window(
                                        joins[request],
                                        meta,
                                        channel,
                                        aligned,
                                        mode,
                                        staging,
                                        work.path,
                                        own,
                                        stop,
                                    )
                            else:
                                out = list(events.voice(meta, channel, mode, staging, work.path))
                        elif name != "observe" and name not in DECLARED:
                            detector = readers[name]
                            for item in detector.examine(channel, context):
                                keep = detector.types if work.retain else ()
                                evidence = check(
                                    item, detector.types, detector.facts, keep, taxonomy
                                )
                                row.add(evidence)
                                if best is None or evidence.certainty > best.certainty:
                                    best = evidence
                                if evidence.type in events.METADATA:
                                    metadata_only = True
                                    row.restrictions.append((0, 2**63 - 1))
                                    protected.add((tune.centre, tune.width))
                                    out.append(events.metadata(meta, channel, name, evidence))
                                elif not restricted and not (
                                    item.facts.get("encrypted") or item.facts.get("protected")
                                ):
                                    out.extend(
                                        events.messages(meta, channel, name, evidence, work.retain)
                                    )
                    # A stateful reader may require earlier input to verify a
                    # selected event. Never publish or checkpoint this prefix.
                    if saved and saved.get("warm_up"):
                        sensor_history.pop(request, None)
                        timings[request.decoder] += time.monotonic() - before
                        continue
                    # Selective DMR replay replaces only the owned part of a cut.
                    # Neither another checked burst nor fallback energy in the
                    # bank overlap belongs to that replacement.
                    owned_first = None
                    if name == "packet-dmr" and saved:
                        owned_first = round(histories[request].owned_since * meta.rate_hz)
                        out = [event for event in out if event[1]["sample_offset"] >= owned_first]
                    elif isinstance(packet_history, events.LongPacketJoin):
                        owned_first = round(packet_history.owned_since * meta.rate_hz)
                    # Uncertain pages stay local and cannot certify a find.
                    found = (
                        sum(bool(r.get("passed")) for _, r in out)
                        if name == "packet-pocsag"
                        else len(out)
                    )
                    present = bool(found) or (request in joins and joins[request].present)
                    if request not in tracks:
                        job.outcome(name, found or int(present or best is not None))
                    # Keep raw presence for the attempt ledger and fallback observations.
                    accepted = (
                        sensor_history[request].reconcile(first, stop, out)
                        if name == SENSOR
                        else out
                    )
                    if present and name in EXTRA and name not in signalling.MODULES:
                        row.state = "found"
                        row.protocol = (
                            name.removeprefix("listen-")
                            if name.startswith("listen-")
                            else name.removeprefix("packet-")
                        )
                        row.frames += len(accepted) if name == SENSOR else found
                        row.certainty = (
                            Certainty.MEASURED
                            if row.protocol in events.ANALOGUE
                            or all(k == "observations" for k, _ in out)
                            else Certainty.DECODED
                        )
                    if work.retain:
                        events.annotate(
                            accepted, channel, name, build(name), first, stop, meta.rate_hz
                        )
                        row.output.extend(accepted)
                        if not restricted and (
                            active
                            or present
                            or best
                            or (request in tracks and passes)
                            or (name == "observe" and not work.gated)
                        ):
                            if not work.saved and not metadata_only:
                                cache = bool(
                                    {
                                        name,
                                        name[7:]
                                        if request in tracks
                                        else row.protocol
                                        if out
                                        else name,
                                        best.type if best else "unknown" if not out else name,
                                    }.intersection(work.cache_types)
                                )
                                if saved is None or (cache and saved.get("index_only")):
                                    assert encoded is not None
                                    current = events.pack(
                                        staging,
                                        meta,
                                        channel,
                                        encoded,
                                        work.cache_limit if cache else 0,
                                    )
                                    # The last decimated sample can round one input
                                    # sample away from the actual end of the file.
                                    current["stop"] = stop / meta.rate_hz
                                    if passes:
                                        current["passes"] = passes
                                    if saved is None:
                                        saved = current
                                    else:
                                        saved.clear()
                                        saved.update(current)
                                row.cuts.append(saved)
                            evidence = None if present else best
                            kind = evidence.type if evidence else "unknown"
                            # A key-train measurement already describes the unknown
                            # pulses themselves. Do not count every key as another signal.
                            measured = name in signalling.MODULES and any(
                                k == "observations" and v.get("mode") == "unknown" for k, v in out
                            )
                            if (
                                not measured
                                and kind not in reported
                                and (present or request.reason is None)
                            ):
                                unknown = [
                                    event
                                    for event in events.observations(meta, channel, name, evidence)
                                    if not present
                                    or (
                                        event[1]["timing"] == "energy"
                                        # A continuous carrier across the entire cut
                                        # necessarily contains the detected transmission.
                                        and event[1]["duration_s"] < channel.seconds
                                    )
                                ]
                                if owned_first is not None:
                                    unknown = [
                                        e for e in unknown if e[1]["sample_offset"] >= owned_first
                                    ]
                                events.annotate(
                                    unknown, channel, name, build(name), first, stop, meta.rate_hz
                                )
                                row.output.extend(unknown)
                                reported.add(kind)
                        row.attempts.append(
                            (
                                first,
                                stop,
                                saved["name"] if saved else None,
                                "found" if present or best or tracked_hit else "empty",
                            )
                        )
                except Exception as exc:  # noqa: BLE001 - isolate detector failures without copying content
                    errors[request] = type(exc).__name__
                timings[request.decoder] += time.monotonic() - before
            completed()
            started = time.monotonic()
        for req, group in tracks.items():
            if req not in errors:
                before = time.monotonic()
                try:
                    with job.reader(req.decoder):
                        for track in group:
                            follow(req, track.finish())
                except Exception as exc:  # noqa: BLE001 - isolate reader failures
                    errors[req] = type(exc).__name__
                timings[req.decoder] += time.monotonic() - before
        for req, collector in joins.items():
            if req not in errors:
                try:
                    with job.reader(req.decoder):
                        collector.finish()
                except Exception as exc:  # noqa: BLE001 - same request boundary as feed
                    errors[req] = type(exc).__name__
        if not rows:
            raise RecordingError("no complete samples")
        rows = {k: r for k, r in rows.items() if k[0] not in errors}
        if work.retain:
            events.remove_covered(rows.values(), meta.rate_hz)
        for (request, _), row in rows.items():
            if disk:
                for cut in row.cuts:
                    cut["source_sha256"] = disk.hexdigest()
            name = request.decoder
            if name.removeprefix("packet-") in events.SHORT_PACKET_RATES:
                row.distinct_packets(work.meta.rate_hz)
            if row.failures is not None:
                good[name] += row.checked_words
                bad[name] += row.failures
            elif name in PACKETS:
                good[name] += (
                    sum(1 for _, r in row.output if r.get("passed") and r.get("check"))
                    if work.retain
                    else (row.frames if row.certainty == Certainty.DECODED else 0)
                )
            elif row.certainty == Certainty.DECODED:
                good[name] += row.checked_words or sum(
                    1 for _, r in row.output if r.get("passed") and r.get("check")
                )
            # Fallback observations keep an empty channel available for replay.
            # They are stored rows, but are not a successful reader result.
            returned[name] += (
                sum(
                    item.get("mode") != "unknown"
                    and (name != "packet-pocsag" or bool(item.get("passed")))
                    for _, item in row.output
                )
                if work.retain
                else row.frames
            )
        job.stage("load", job.input_seconds)
        job.stage("transform", max(0.0, transform - float(job.input_seconds)))
        versions = {r.decoder: r.version for r in work.requests}
        for name, seconds in timings.items():
            detail = {}
            # Older installations accept only the timing and check counters.
            if any(
                p.name == "build" or p.kind == inspect.Parameter.VAR_KEYWORD
                for p in inspect.signature(job.stage).parameters.values()
            ):
                detail.update(build=build(name), results=returned[name], version=versions[name])
            job.stage(
                "decode", seconds, decoder=name, passed=good[name], failed=bad[name], **detail
            )
        job.rows(sum(len(row.output) for row in rows.values()) if work.retain else len(rows))
        job.finish(seconds=elapsed, error=next(iter(errors.values()), None))
        return rows, errors, elapsed, digest.hexdigest() if digest else checksum
    except Exception as exc:
        job.finish(error=exc)
        # A local recording worker can keep the original traceback. The
        # process pool must still return only error classes across IPC.
        if work.raise_scan_errors:
            raise
        return {}, {r: type(exc).__name__ for r in work.requests}, 0, None
