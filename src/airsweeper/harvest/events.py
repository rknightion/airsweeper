"""Private event output. Only checked, clear content can enter the message table."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterator
from compression import zstd
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from airsweeper.channel import Channel
from airsweeper.listen_devices import DEVICES, PACKET_LEAD_DIVISOR, PACKET_LOOKAHEAD
from airsweeper.model import Certainty, Evidence
from airsweeper.sigmf import Meta

from . import checkpoint
from .calls import Calls

type Event = tuple[str, dict]
SENSOR = "packet-sensor-rtl433"
METADATA = frozenset({"wfm", "rds", "dab", "gsm", "umts", "wcdma", "lte", "nr"})
ANALOGUE = {
    "am",
    "airband-am",
    "military-am",
    "nfm",
    "marine-fm",
    "amateur-fm",
    "repeater-fm",
    "business-fm",
    "short-fm",
    "usb",
    "lsb",
}


def annotate(
    rows: list[Event], channel: Channel, decoder: str, build: str, first: int, stop: int, rate: int
) -> None:
    """Keep window estimates distinct from any reader's frame measurements."""
    if not rows:
        return
    level = 10 * math.log10(max(float(np.mean(channel.envelope**2)), 1e-20))
    for _, row in rows:
        row.update(
            decoder=decoder,
            decoder_version=build,
            window_first=first,
            window_samples=stop - first,
            window_width_hz=channel.candidate.width_hz,
        )
        duration = row.get("duration_s", row.get("seconds"))
        if duration is not None:
            row["length_samples"] = round(duration * rate)
        row.setdefault("width_hz", channel.candidate.width_hz)
        row.setdefault("level_db", row.get("dbfs", level))
        row.setdefault("snr_db", channel.candidate.snr_db)
        row["measurement_window_s"] = channel.seconds
        if "seconds" in row:
            row.setdefault("duration_s", row["seconds"])
        data = row.get("decoded", row.get("facts", {}))
        for key in ("measurements", "parties"):
            if key in data:
                row[key] = data[key]


def stamp(meta: Meta, channel: Channel, mode: str, decoder: str, delay: float = 0) -> dict:
    at = round((channel.times[0].start + delay) * meta.rate_hz)
    origin = datetime.fromisoformat(meta.start)
    if origin.tzinfo is None:
        raise ValueError("an offset or Z is required")
    return {
        "utc": (origin.astimezone(UTC) + timedelta(seconds=at / meta.rate_hz)).isoformat(),
        "frequency_hz": channel.candidate.centre_hz,
        "sample_offset": at,
        "mode": mode,
        "decoder": decoder,
    }


def messages(
    meta: Meta, channel: Channel, decoder: str, evidence: Evidence, retain: bool
) -> Iterator[Event]:
    if evidence.certainty != Certainty.DECODED:
        return
    if evidence.facts.get("encrypted") or evidence.facts.get("protected"):
        return
    item = stamp(meta, channel, evidence.type, decoder)
    item.update(
        passed=True,
        check=evidence.facts.get("check")
        or ("BCH and parity" if evidence.type == "pocsag" else "detector"),
        timing="window",
        duration_s=channel.seconds,
    )
    for index, text in enumerate((evidence.content if retain else ()) or (None,)):
        decoded = dict(evidence.facts)
        if text:
            decoded["text"] = text
        yield "messages", {**item, "decoded": decoded, "event_index": index}


def read_checks(channel: Channel, mode: str):
    """Load the optional checked packet reader only for an explicit request."""
    from importlib import import_module

    from .decode import MODULES

    return import_module("airsweeper." + MODULES[mode]).read(channel.iq, channel.rate_hz, mode)


# A single strong neighbour can otherwise set the burst threshold for
# several seconds. Keep the demodulator's rate independent of the bank.
SHORT_PACKET_RATES = {"e9ca": 100_000, "fhss-23000": 100_000, "telemetry-crc8": 150_000}


def short_packets(channel: Channel, mode: str, reader):
    from scipy.signal import resample_poly

    target = SHORT_PACKET_RATES[mode]
    common = math.gcd(target, channel.rate_hz)
    iq = (
        channel.iq
        if target == channel.rate_hz
        else resample_poly(channel.iq, target // common, channel.rate_hz // common)
    )
    if mode == "e9ca":
        yield from reader(iq, target, mode)
        return
    margin = target // 5
    # Try both windows near a boundary. A burst can be too weak to see
    # beside an earlier neighbour. Suppress only repeated checks of the
    # same bytes at the same onset, keeping later repeats.
    seen = {}
    for start in range(0, len(iq), target):
        for delay, check, fields in reader(iq[start : start + target + margin], target, mode):
            onset = start / target + delay
            frame = fields.get("frame_hex")
            if frame and abs(seen.get(frame, -1) - onset) < 0.001:
                continue
            if frame:
                seen[frame] = onset
            yield onset, check, fields


class PageJoin:
    """Recover pages straddling successive cuts on one tuning in one recording."""

    HISTORY_SECONDS = 4

    def __init__(self):
        self.tail = np.empty(0, np.complex64)
        self.rate = 0
        self.stop = 0
        self.seen = []

    def join(self, channel, mode, rows, extra=None):
        from airsweeper import listen_paging, listen_store

        rate = channel.rate_hz
        first = round(channel.times[0].start * rate)
        overlap = self.stop - first
        # Use the existing samples once. No resampling across a gap, a
        # different channel rate, a backward seek or an unrelated file.
        if rate != self.rate or not 0 <= overlap < min(len(self.tail), len(channel.iq)):
            self.tail = np.empty(0, np.complex64)
            self.seen = []
            self.stop = first
            overlap = 0
        guard = self.HISTORY_SECONDS * rate
        prior = self.tail[: len(self.tail) - overlap]
        seen = list(self.seen)
        fresh = []
        for t, check, d in rows:
            at = first + round(t * rate)
            key = listen_store.page_identity(d)
            if (
                check
                and at < self.stop
                and any(k == key and abs(at - u) < rate * 0.005 for u, k in self.seen)
            ):
                continue
            fresh.append((t, check, d))
            if check:
                seen.append((at, key))
        # Only the ordinary pass owns the word counters. A replay
        # replaces a range by onset, so read through its right edge too.
        seams = []
        end = first + len(channel.iq)
        if len(prior):
            seams.append((first - len(prior), np.concatenate([prior, channel.iq[:guard]])))
        if extra is not None and len(extra.iq) > len(channel.iq):
            start = max(0, len(channel.iq) - guard)
            seams.append((first + start, extra.iq[start : len(channel.iq) + guard]))
        for origin, seam in seams:
            for t, check, d in listen_paging.read(seam, rate, mode)[0]:
                at = origin + round(t * rate)
                if not check or at >= end or d["time_basis"] == "range":
                    continue
                if extra is not None and at < max(first, self.stop):
                    continue
                key = listen_store.page_identity(d)
                if not any(key == k and abs(at - u) < rate * 0.005 for u, k in seen):
                    fresh.append(((at - first) / rate, check, d))
                    seen.append((at, key))
        self.rate = rate
        self.stop = first + len(channel.iq)
        self.tail = (
            np.concatenate([prior, channel.iq])[-guard:].copy()
            if len(channel.iq) < guard
            else channel.iq[-guard:].copy()
        )
        self.seen = [(u, k) for u, k in seen if u >= self.stop - guard]
        return sorted(fresh, key=lambda r: r[0])


class DmrJoin:
    """Keep enough earlier samples to recover a header clipped at a cut's left edge."""

    def __init__(self):
        self.rate = self.first = self.stop = 0
        self.owned_since = 0.0
        self.tail = np.empty(0, np.complex64)

    def packets(self, meta: Meta, channel: Channel, decoder: str, retain: bool, extra):
        from airsweeper import listen_dmr

        rate = channel.rate_hz
        first = round(channel.times[0].start * rate)
        size = channel.iq.size
        overlap = self.stop - first
        before = None
        owned = 0
        if rate == self.rate and self.first < first and 0 <= overlap < size:
            owned = overlap
            before = self.tail[: max(0, len(self.tail) - overlap)]
        self.rate, self.first, self.stop = rate, first, first + size
        self.owned_since = channel.times[0].start + owned / rate
        self.tail = channel.iq[-round(rate * listen_dmr.DATA_EDGE) :].copy()

        def run():
            raw, counts = listen_dmr.read(
                channel.iq,
                rate,
                data_before=before,
                data_after=None if extra is None else extra.iq[size:],
                data_owned=owned / rate,
            )
            return packet_events(meta, channel, decoder, retain, raw), counts

        guard = (
            hashlib.sha256(memoryview(before).cast("B")).hexdigest() if before is not None else None
        )
        key = ("packet", decoder, retain, owned, guard)
        return checkpoint.capture(channel, key, run, extra=extra)


LONG_PACKET_LOOKAHEAD = {
    "packet-" + mode: PACKET_LOOKAHEAD[DEVICES[mode][0]] for mode in ("lora", "sigfox")
}


class LongPacketJoin:
    """Assign a long packet to its onset, not the cut that finishes reading it."""

    def __init__(self):
        self.rate = self.first = self.stop = self.owned = 0
        self.owned_since = 0.0
        self.tail = self.prefix = np.empty(0, np.complex64)
        self.recent: list[tuple[int, int, tuple[str, int, str]]] = []

    def feed(self, channel: Channel) -> None:
        rate = channel.rate_hz
        start = channel.times[0].start
        first = round(start * rate)
        size = channel.iq.size
        overlap = self.stop - first
        self.owned = 0
        self.prefix = self.tail[:0]
        if rate == self.rate and self.first < first and 0 <= overlap < size:
            self.owned = overlap
            self.prefix = self.tail[: max(0, self.tail.size - overlap)]
        else:
            self.recent.clear()
        self.rate, self.first, self.stop = rate, first, first + size
        self.owned_since = start + self.owned / rate
        # Normally the bank supplies enough lead. At a minute boundary it
        # drops its history, so keep a short lead from the adjoining cut.
        self.tail = channel.iq[max(0, size - rate // PACKET_LEAD_DIVISOR) :].copy()

    def packets(self, meta: Meta, channel: Channel, decoder: str, retain: bool, extra):
        from airsweeper import listen_fields

        sigfox = decoder == "packet-sigfox"
        rate = channel.rate_hz
        size = channel.iq.size
        end = size + rate * LONG_PACKET_LOOKAHEAD[decoder]
        right = channel.iq[:0] if extra is None else extra.iq[size:end]

        def run():
            iq = channel.iq
            if not retain and not self.prefix.size and extra is not None:
                iq = extra.iq[:end]
            elif self.prefix.size or right.size:
                iq = np.concatenate((self.prefix, iq, right))
            raw = []
            for delay, check, fields in listen_fields.packets(iq, rate, decoder[7:]):
                at = round(delay * rate) - self.prefix.size
                if self.owned <= at < size:
                    raw.append((at / rate, check, fields))
            return packet_events(meta, channel, decoder, retain or sigfox, raw), None

        guard = (
            hashlib.sha256(memoryview(self.prefix).cast("B")).hexdigest()
            if self.prefix.size
            else None
        )
        key = ("packet", decoder, retain, self.owned, guard)
        if sigfox and not retain:
            # Rebuild seam state without writing private frame fields to the journal.
            out, counts = run()
        else:
            out, counts = checkpoint.capture(channel, key, run, extra=extra)
        if sigfox:
            stop = round(channel.times[-1].stop * meta.rate_hz)
            out = self.sigfox_seam(out, stop, meta.rate_hz, retain)
        return out, counts

    def sigfox_seam(self, out: list[Event], stop: int, rate: int, retain: bool) -> list[Event]:
        from airsweeper.listen_sigfox import SAME_CARRIER_HZ, SAME_PACKET_SECONDS

        # Two valid DBPSK phases can date one frame on opposite sides of the
        # seam. Keep the first estimate, without merging simultaneous carriers.
        margin = round(rate * SAME_PACKET_SECONDS)
        recent = []
        owned = []
        for kind, item in out:
            fields = item["decoded"]
            key = fields["header_hex"], fields["copy"], fields["frame_class"]
            at, hz = item["sample_offset"], fields["offset_hz"]
            if any(
                abs(at - t) < margin and abs(hz - f) < SAME_CARRIER_HZ and key == k
                for t, f, k in self.recent
            ):
                continue
            if at >= stop - margin:
                recent.append((at, hz, key))
            if not retain:
                item["decoded"] = {}
            owned.append((kind, item))
        self.recent = recent
        return owned


def packets(
    meta: Meta, channel: Channel, decoder: str, retain: bool, *, history=None, extra=None
) -> tuple[list[Event], tuple[int, int] | None]:
    if isinstance(history, (DmrJoin, LongPacketJoin)):
        return history.packets(meta, channel, decoder, retain, extra)

    def run():
        return _packets(meta, channel, decoder, retain, history=history, extra=extra)

    if history is not None:
        return run()
    return checkpoint.capture(channel, ("packet", decoder, retain), run, extra=extra)


def _packets(
    meta: Meta, channel: Channel, decoder: str, retain: bool, *, history=None, extra=None
) -> tuple[list[Event], tuple[int, int] | None]:
    from importlib import import_module

    from airsweeper import listen_fields

    from .decode import MODULES

    mode = decoder.removeprefix("packet-")
    counts = None
    if (
        mode in getattr(listen_fields, "MEASUREMENT_READERS", {})
        or mode == "eurochron"
        or MODULES.get(mode) == "listen_pulses"
    ):
        from scipy.signal import resample_poly

        target = 48000 if mode == "nav-ident" else channel.rate_hz
        if mode == "dme" and target < 2_000_000:
            raise ValueError("insufficient bandwidth for DME")
        common = math.gcd(target, channel.rate_hz)
        samples = (
            channel.iq
            if target == channel.rate_hz
            else resample_poly(channel.iq, target // common, channel.rate_hz // common)
        )
        read = import_module("airsweeper." + MODULES[mode]).read
        if history is None:
            raw = read(samples, target, mode)
        else:
            raw = read(samples, target, mode, history=history, origin=channel.times[0].start)
    elif mode == "iridium":
        raw = listen_fields.packets(
            channel.iq, channel.rate_hz, mode, centre=channel.candidate.centre_hz
        )
    elif mode in ("pocsag", "flex", "dmr", "dcs"):
        raw, counts = read_checks(channel, mode)
        if history is not None and mode in ("pocsag", "flex"):
            raw = history.join(channel, mode, raw, extra)
    else:
        if not decoder.startswith("packet-"):
            reader = listen_fields.narrow
        elif mode in getattr(listen_fields, "PACKET_READERS", {}):
            reader = vars(listen_fields)["packets"]
        else:
            reader = import_module("airsweeper." + MODULES[mode]).read
        raw = (
            short_packets(channel, mode, reader)
            if mode in SHORT_PACKET_RATES
            else reader(channel.iq, channel.rate_hz, mode)
        )
    return packet_events(meta, channel, decoder, retain, raw), counts


def _sensor_fingerprint(fields: dict) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


class SensorOverlap:
    """Match checked reports one for one against the previous cut of this reader."""

    def __init__(self) -> None:
        self.first = self.stop = 0
        self.previous: Counter[tuple[int, str]] = Counter()

    def reconcile(self, first: int, stop: int, rows: list[Event]) -> list[Event]:
        overlap_stop = min(stop, self.stop) if self.first < first else first
        current: Counter[tuple[int, str]] = Counter()
        kept = []
        for kind, row in rows:
            at = row["sample_offset"]
            if kind == "messages" and row.get("passed") and row.get("check"):
                fingerprint = row.pop("_sensor_fingerprint", None)
                if first <= at < stop:
                    fields = row.get("decoded")
                    if not fingerprint and isinstance(fields, dict) and fields:
                        fingerprint = _sensor_fingerprint(fields)
                    # A check and a timestamp do not identify a payloadless report.
                    if fingerprint:
                        key = at, fingerprint
                        # Record the full read, not just the extra copies it contributed.
                        current[key] += 1
                        if at < overlap_stop and self.previous[key]:
                            self.previous[key] -= 1
                            continue
            kept.append((kind, row))
        self.first, self.stop, self.previous = first, stop, current
        return kept


def packet_events(meta, channel, decoder, retain, raw) -> list[Event]:
    from airsweeper import listen_store

    mode = decoder.removeprefix("packet-")
    output: list[Event] = []
    copies: dict[tuple[int, str], int] = {}
    for index, (delay, check, decoded) in enumerate(raw):
        item = stamp(meta, channel, mode, decoder, delay)
        if decoded.get("encrypted") or decoded.get("protected"):
            if mode != "dmr" or not check:
                continue
            decoded = {
                k: decoded[k]
                for k in (
                    "protected",
                    "type",
                    "slot_type",
                    "slot",
                    "colour",
                    "level_db",
                    "width_hz",
                    "crc",
                )
                if k in decoded
            }
        if decoded.get("certainty") == "measured" and not check:
            item.update(
                timing="measurement",
                width_hz=decoded.get("width_hz", channel.candidate.width_hz),
                duration_s=decoded.get("duration_s", max(0.0, channel.seconds - delay)),
                facts=decoded if retain else {},
                modulation=decoded.get("modulation"),
                group_id=f"{mode}:{channel.candidate.centre_hz}",
            )
            for key in ("snr_db", "level_db"):
                if isinstance(decoded.get(key), (int, float)):
                    item[key] = decoded[key]
            output.append(("observations", item))
            continue
        if not check and not (mode == "pocsag" and decoded.get("certainty") == "uncertain"):
            continue
        if "time_window_s" in decoded:
            basis = decoded.get("time_basis", "range")
            item.update(
                timing="window" if basis == "range" else basis,
                time_basis=basis,
                duration_s=decoded["time_window_s"],
                event_index=index,
            )
            if mode in {"pocsag", "flex"}:
                identity = listen_store.page_identity(decoded)
                key = item["sample_offset"], identity
                ordinal = copies.get(key, 0)
                item["event_index"] = f"{identity}:{ordinal}"
                copies[key] = ordinal + 1
        item.update(passed=bool(check), check=check, decoded=decoded if retain else {})
        if decoder == SENSOR and not retain and decoded:
            # Only the opaque comparison key reaches the private summary checkpoint.
            item["_sensor_fingerprint"] = _sensor_fingerprint(decoded)
        for field in ("width_hz", "duration_s", "snr_db", "level_db"):
            if isinstance(decoded.get(field), (int, float)):
                item[field] = decoded[field]
        if (
            retain
            and check
            and decoded.get("position_format")
            and all(decoded.get(k) is not None for k in ("latitude", "longitude"))
        ):
            item.update(
                format=decoded["position_format"],
                mode=decoded["position_format"],
                latitude=decoded["latitude"],
                longitude=decoded["longitude"],
            )
            output.append(("positions", item))
        else:
            output.append(("messages", item))
    return output


def metadata(meta: Meta, channel: Channel, decoder: str, evidence: Evidence) -> Event:
    row = stamp(meta, channel, evidence.type, decoder)
    row.update(timing="window", duration_s=channel.seconds, metadata_only=True)
    if evidence.type == "rds" and evidence.content:
        row["station"] = evidence.content[0]
    for field in ("station", "network"):
        if isinstance(evidence.facts.get(field), str):
            row[field] = evidence.facts[field]
    return "observations", row


def _span(kind, item, rate):
    """Sample bounds of a transmission, excluding search and uncertainty windows."""
    if item.get("timing") == "window" or item.get("metadata_only"):
        return None
    if kind == "observations":
        if item.get("mode") == "unknown" or not item.get("facts", {}).get("duration_s"):
            return None
    elif kind != "calls" and not item.get("passed"):
        return None
    first = item["sample_offset"]
    length = item.get("length_samples", 0)
    # A paging address or frame time locates a word. Its uncertainty is
    # not a measured duration of the transmission.
    if item.get("time_basis") == "address":
        speed = item.get("decoded", {}).get("speed")
        length = round(32 * rate / speed) if speed in (512, 1200, 2400) else 0
    elif item.get("time_basis") == "frame" and item.get("decoder") == "packet-flex":
        # listen_paging anchors sync A. A verified phase interleaves
        # 88 words over 1.76 s, after the sync and frame information.
        length = round((96 / 1600 + 1.76) * rate)
    if not length and item.get("decoder") == "packet-dmr":
        # listen_dmr timestamps sync, 11.25 ms into a 27.5 ms burst.
        first -= round(0.01125 * rate)
        length = round(0.0275 * rate)
    if not length and item.get("decoder") == "mpt":
        # listen_mpt timestamps the 16-bit sync before the 64-bit word.
        length = round(80 * rate / 1200)
    # The energy detector integrates in five-millisecond bins.
    margin = round(rate / 200)
    return first - margin, first + max(1, length) + margin


def _merge_spans(spans):
    merged = []
    for first, stop in sorted(spans):
        if merged and first <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(stop, merged[-1][1])
        else:
            merged.append((first, stop))
    return merged


def _overlaps(spans, first, stop):
    i = bisect_left(spans, (stop,))
    return i > 0 and spans[i - 1][1] > first


def remove_covered(rows, rate):
    """Resolve fallback bursts after late packets and joined calls are complete."""
    by_channel = defaultdict(list)
    for result in rows:
        for kind, item in result.output:
            if span := _span(kind, item, rate):
                by_channel[item["frequency_hz"]].append(span)

    # Merge once per channel so long calls and repeated headers do not
    # turn a busy input into a scan of every message for every burst.
    for hz, spans in by_channel.items():
        by_channel[hz] = _merge_spans(spans)

    def covered(kind, item):
        if kind != "observations" or item.get("mode") != "unknown" or item["timing"] != "energy":
            return False
        spans = by_channel.get(item["frequency_hz"])
        if not spans:
            return False
        first = item["sample_offset"]
        return _overlaps(spans, first, first + item["length_samples"])

    for result in rows:
        result.output = [event for event in result.output if not covered(*event)]


def observations(
    meta: Meta,
    channel: Channel,
    decoder: str,
    evidence: Evidence | None,
    *,
    present: bool,
    owned_first: int | None,
    checked: list[Event],
) -> Iterator[Event]:
    """Measure energy groups separated by 20 ms only if they keep a row."""
    c = channel.candidate
    facts = evidence.facts if evidence else {}
    mode = evidence.type if evidence else "unknown"
    power = channel.envelope**2
    step = max(1, channel.rate_hz // 200)
    starts = np.arange(0, power.size, step)
    level = np.add.reduceat(power, starts) / np.minimum(step, power.size - starts)
    active = np.flatnonzero(level > channel.noise_power * 2.5)
    groups = np.split(active, np.flatnonzero(np.diff(active) > 4) + 1)
    coverage = _merge_spans(
        span
        for kind, row in checked
        if kind in {"messages", "positions"}
        and row["frequency_hz"] == c.centre_hz
        and (span := _span(kind, row, meta.rate_hz))
    )
    pending = []
    for group in groups:
        first = int(group[0] * step) if group.size else 0
        stop = min(int((group[-1] + 1) * step), power.size) if group.size else power.size
        duration = (stop - first) / channel.rate_hz
        # A whole-cut fallback cannot describe energy separate from a reader hit.
        if present and (not group.size or duration >= channel.seconds):
            continue
        item = stamp(meta, channel, mode, decoder, first / channel.rate_hz)
        at = item["sample_offset"]
        if owned_first is not None and at < owned_first:
            continue
        if (
            coverage
            and group.size
            and mode == "unknown"
            and _overlaps(coverage, at, at + round(duration * meta.rate_hz))
        ):
            continue
        item.update(
            timing="energy" if group.size else "window",
            width_hz=c.width_hz,
            duration_s=duration,
            level_db=10 * math.log10(max(float(np.mean(power[first:stop])), 1e-20)),
        )
        pending.append(item)
    if not pending:
        return
    del power  # Do not keep another sample array alive during measurement.
    m = channel.measurements
    modulation = ",".join(sorted(m.waveform)) or None
    for item in pending:
        item.update(
            modulation=modulation,
            symbol_rate=facts.get("symbol_rate") or facts.get("baud"),
            deviation_hz=m.deviation_hz,
            occupied_hz=m.occupied_hz,
            line_hz=m.line_hz,
            sync=facts.get("sync"),
            layout=facts.get("layout"),
            group_id=f"{c.centre_hz}:{c.width_hz}:{m.levels}",
            facts=facts,
        )
        yield "observations", item


def restore(folder: Path, packed: dict) -> Channel:
    from airsweeper.model import Candidate, Span

    name = packed["name"]
    if len(name) != 64 or any(c not in "0123456789abcdef" for c in name):
        raise ValueError("invalid interval")
    if "source_path" in packed:
        from . import slices

        return slices.recut(Path(packed["source_path"]), packed)
    if packed.get("sigmf"):
        from . import slices

        iq = slices.load(folder, packed)
    else:
        # Older private indexes contained one compressed complex64 window.
        data = (folder / "intervals" / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != name:
            raise ValueError("damaged interval")
        iq = np.frombuffer(zstd.decompress(data), np.complex64)
    spans = (Span(packed["start"], packed["start"] + iq.size / packed["rate"]),)
    hz, width = packed["hz"], packed["width"]
    c = Candidate(
        0, hz - width // 2, hz - width // 2 + width, hz, packed["mean"], packed["peak"], 1, spans
    )
    return Channel(c, packed["rate"], iq, spans, packed["noise"])


def pack(root: Path, meta: Meta, channel: Channel, encoded: tuple, limit: int) -> dict:
    from . import slices

    c = channel.candidate
    ref = slices.save(root, meta, channel, encoded, limit) if limit else None
    if not ref:
        # Keep a stable digest for the replay ledger without publishing IQ.
        ref = {
            "index_only": True,
            "name": hashlib.sha256(memoryview(encoded[0]).cast("B")).hexdigest(),
        }
    return {
        **ref,
        "start": channel.times[0].start,
        "stop": channel.times[-1].stop,
        "rate": channel.rate_hz,
        "noise": channel.noise_power,
        "hz": c.centre_hz,
        "width": c.width_hz,
        "mean": c.snr_db,
        "peak": c.peak_db,
    }


def picture_mode(mode: str) -> bool:
    return mode in {"sstv", "feldhell"} or mode.startswith(("atv-", "datv-"))


def voice(
    meta: Meta, channel: Channel, mode: str, folder: Path, path: Path, *, pcm: bool = False
) -> Iterator[Event]:
    def run():
        return list(_voice(meta, channel, mode, folder, path, pcm=pcm)), None

    rows, _ = checkpoint.capture(channel, ("voice", mode, pcm), run)
    yield from rows


def _voice(
    meta: Meta, channel: Channel, mode: str, folder: Path, path: Path, *, pcm: bool = False
) -> Iterator[Event]:
    """Share the standalone reader. Only publish clear calls after a complete batch."""
    from scipy.signal import resample_poly

    from airsweeper import listen, listen_store
    from airsweeper.listen.bank import RATE
    from airsweeper.listen.recordings import Cut
    from airsweeper.listen_devices import DEVICES

    family, registered = DEVICES.get(mode, ("", RATE))
    rate = registered if family == "amateur" else RATE
    if mode == "broadcast-fm":
        raise ValueError("broadcast FM is metadata only")
    root = folder / "audio"
    root.mkdir(mode=0o700, exist_ok=True)
    origin = datetime.fromisoformat(meta.start)
    start = origin + timedelta(seconds=channel.times[0].start)
    hz = channel.candidate.centre_hz
    cut = Cut(
        path.parent / meta.file,
        start,
        meta.rate_hz,
        meta.centre_hz,
        meta.usable_hz or meta.rate_hz,
        meta.format,
        meta.scale,
        round(channel.times[0].start * meta.rate_hz),
        round(channel.times[-1].stop * meta.rate_hz),
        meta.frames,
        meta.radio,
        source_start=meta.start,
        source_samples=meta.samples or None,
    )
    factor = math.gcd(channel.rate_hz, rate)
    iq = resample_poly(channel.iq, rate // factor, channel.rate_hz // factor).astype(
        np.complex64, copy=False
    )
    with tempfile.TemporaryDirectory(dir=root) as staging:
        if pcm:
            batch = listen.decode_channel(cut, hz, iq, mode, codec="wav", work=Path(staging))
        else:
            batch = listen.decode_channel(cut, hz, iq, mode, work=Path(staging))
        channel_id = (
            hashlib.sha256(memoryview(channel.iq).cast("B")).digest() if batch.calls else b""
        )
        if batch.retry:
            raise ValueError("incomplete audio batch")
        for kind, rows in (
            ("calls", batch.calls),
            ("messages", batch.messages),
            ("positions", batch.positions),
            ("observations", getattr(batch, "observations", ())),
        ):
            for row in rows:
                if row.get("encrypted") or row.get("status") == "encrypted-skip":
                    if kind != "calls":
                        continue
                    row.update(encrypted=True, status="encrypted-skip", file="")
                    if row.get("time_basis") == "range":
                        # A later positive for this pair can share the window start.
                        # Audio uses index zero and confirmed calls use positive indices.
                        row.update(
                            timing="window",
                            event_index=-listen_store.call_index(
                                row.get("source"), row.get("destination")
                            ),
                        )
                if (
                    kind in {"observations", "messages"}
                    and picture_mode(mode)
                    and "file" in row.get("decoded", {})
                ):
                    picture = row["decoded"]
                    digest = picture["sha256"]
                    name = picture["file"]
                    if (
                        not isinstance(digest, str)
                        or len(digest) != 64
                        or name != digest + ".ppm"
                        or Path(name).name != name
                    ):
                        raise ValueError("invalid picture name")
                    source = Path(staging) / name
                    if (
                        source.is_symlink()
                        or hashlib.sha256(source.read_bytes()).hexdigest() != digest
                    ):
                        raise ValueError("invalid picture digest")
                    source.chmod(0o600)
                    try:
                        os.link(source, root / name)
                    except FileExistsError:
                        if (root / name).is_symlink() or (
                            root / name
                        ).read_bytes() != source.read_bytes():
                            raise ValueError("conflicting picture") from None
                if kind == "observations":
                    row.update(timing="measurement", group_id=f"{mode}:{hz}")
                elif kind == "positions":
                    row.update(passed=True, check=listen_store.POSITION_CHECKS[row["format"]])
                elif kind == "calls" and row.get("encrypted"):
                    pass
                elif kind == "calls":
                    name = row["file"]
                    suffix = ".wav" if pcm else ".mp3"
                    if not name or name != Path(name).name or not name.endswith(suffix):
                        raise ValueError("missing audio")
                    source = Path(staging) / name
                    # Codec output is not byte stable. Key retries by the source
                    # samples and call, so a failed transaction cannot overwrite
                    # the previous audio or create another copy on every replay.
                    identity = (
                        cut.first,
                        cut.stop,
                        meta.start,
                        hz,
                        row["utc"],
                        row["mode"],
                        row.get("slot"),
                        row.get("source"),
                        row.get("destination"),
                    )
                    target = (
                        hashlib.sha256(channel_id + repr(identity).encode()).hexdigest() + suffix
                    )
                    source.chmod(0o600)
                    if source.stat().st_size == 0:
                        raise ValueError("empty audio")
                    try:
                        os.link(source, root / target)
                    except FileExistsError:
                        current = root / target
                        if (
                            current.is_symlink()
                            or not current.is_file()
                            or current.stat().st_size == 0
                        ):
                            raise ValueError("invalid retained audio") from None
                    row["file"] = target
                elif not row.get("passed") or not row.get("check"):
                    continue
                if "sample_offset" not in row:
                    n = round((datetime.fromisoformat(row["utc"]) - start).total_seconds() * rate)
                    row["sample_offset"] = round((channel.times[0].start + n / rate) * meta.rate_hz)
                yield kind, row


def call_window(
    calls: Calls,
    meta: Meta,
    core: Channel,
    merged: Channel,
    mode: str,
    folder: Path,
    path: Path,
    first: int,
    stop: int,
) -> list[Event]:
    """Decode with guard samples and keep only the audio owned by this core."""
    from dataclasses import replace

    from airsweeper.model import Span

    if first == calls.next_sample and stop <= calls.until:
        calls.next_sample = stop
        return calls.feed(calls.batch, first, stop)
    rate = merged.rate_hz
    start = merged.times[0].start
    left = max(0, round((core.times[0].start - start - 1) * rate))
    # Decode a single contiguous minute once. Core ownership still cuts
    # the resulting samples on the actual four- or sixty-second boundaries.
    end = core.times[-1].stop
    if first % (60 * meta.rate_hz) == 0:
        end = max(end, first / meta.rate_hz + 60)
    right = min(len(merged.iq), round((end - start + 1) * rate))
    times = (Span(start + left / rate, start + right / rate),)
    narrow = Channel(
        replace(core.candidate, spans=times), rate, merged.iq[left:right], times, core.noise_power
    )
    batch = list(voice(meta, narrow, mode, folder, path, pcm=True))
    calls.batch = batch
    calls.next_sample = stop
    calls.until = round(min(end, merged.times[-1].stop) * meta.rate_hz)
    return calls.feed(batch, first, stop)
