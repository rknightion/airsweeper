"""Private SigMF slices, with a one-second zstd frame index and source timing."""

from __future__ import annotations

import hashlib
import math
import os
import tempfile
from collections.abc import Iterator
from compression import zstd
from contextlib import closing, nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from stat import S_ISREG

import numpy as np

from airsweeper.channel import Channel
from airsweeper.sigmf import Meta, Reader, read_meta, write_meta


def quantise(channel: Channel):
    """Scale the whole interval together. Both passes see exactly the stored samples."""
    x = channel.iq.view(np.float32)
    scale = np.float32(32000 / max(float(np.abs(x).max()), 1e-12))
    raw = np.rint(x * scale).astype("<i2")
    channel.iq = (raw.astype(np.float32) * np.float32(1 / float(scale))).view(np.complex64)
    return raw, float(scale)


def save(root: Path, meta: Meta, channel: Channel, encoded: tuple, limit: int) -> dict | None:
    import fcntl

    raw, scale = encoded
    location = root / "intervals"
    location.mkdir(mode=0o700, exist_ok=True)
    rate = channel.rate_hz
    first = round(channel.times[0].start * meta.rate_hz)
    c = channel.candidate
    digest = hashlib.sha256()
    offsets = []
    with tempfile.TemporaryDirectory(dir=location) as tmp:
        folder = Path(tmp)
        with (folder / "part").open("wb") as stream:
            for i in range(0, len(raw), rate * 2):
                offsets.append(stream.tell())
                frame = zstd.compress(raw[i : i + rate * 2].tobytes(), level=1)
                stream.write(frame)
                digest.update(frame)
            stream.flush()
            os.fsync(stream.fileno())
        key = (meta.file, meta.start, first, c.centre_hz, c.width_hz, rate, scale)
        name = hashlib.sha256(repr(key).encode() + digest.digest()).hexdigest()
        file = name + ".sigmf-data.zst"
        when = datetime.fromisoformat(meta.start) + timedelta(seconds=first / meta.rate_hz)
        target = Meta(
            name,
            "ci16_le",
            rate,
            c.centre_hz,
            channel.iq.size,
            when.isoformat(),
            file,
            radio=meta.radio,
            usable_hz=c.width_hz,
            scale=scale,
            full_scale=1,
            frames=tuple(offsets),
        )
        write_meta(
            folder,
            target,
            [
                {
                    "core:sample_start": 0,
                    "core:sample_count": channel.iq.size,
                    "airsweeper:source": meta.file,
                    "airsweeper:source_first": first,
                    "airsweeper:source_rate": meta.rate_hz,
                    "airsweeper:source_centre_hz": meta.centre_hz,
                    "airsweeper:flat_width_hz": c.width_hz,
                }
            ],
        )
        # Serialise the size check and publication across recording workers.
        with (root / "intervals.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            sidecar = name + ".sigmf-meta"
            used = sum(
                f.stat().st_size
                for f in location.iterdir()
                if f.is_file() and f.name not in (file, sidecar)
            )
            if used + (folder / "part").stat().st_size + (folder / sidecar).stat().st_size > limit:
                return None
            os.replace(folder / "part", location / file)
            os.replace(folder / sidecar, location / sidecar)
    return {"name": name, "sigmf": True, "sha256": digest.hexdigest()}


def load(root: Path, packed: dict):
    name = packed["name"]
    folder = root / "intervals"
    meta = read_meta(folder / (name + ".sigmf-meta"))
    if (
        meta.file != name + ".sigmf-data.zst"
        or meta.rate_hz != packed["rate"]
        or meta.centre_hz != packed["hz"]
        or not meta.frames
    ):
        raise ValueError("wrong slice metadata")
    with (folder / meta.file).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != packed["sha256"]:
            raise ValueError("damaged slice")
    with Reader(folder, meta) as source:
        return source.read(0, meta.samples)


def external(root: Path, meta: Meta, cut: dict, minimum_rate: int) -> tuple[Path, Meta] | None:
    """Find a whole-parent slice with enough rate, the passband and the exact time origin."""
    import json
    from dataclasses import replace

    choices = []
    for document in root.rglob("*.sigmf-meta"):
        if document.parent.name != meta.name and document.parent != root:
            continue
        obj = json.loads(document.read_bytes())
        extra = {
            k.partition(":")[2]: v for k, v in obj["global"].items() if not k.startswith("core:")
        }
        if extra.get("slicer_version") != 3 or Path(extra.get("source", "")).name != meta.file:
            continue
        if cut.get("source_sha256") and extra.get("source_sha256") != cut["source_sha256"]:
            continue
        if (
            extra.get("source_rate") != meta.rate_hz
            or extra.get("source_centre_hz") != meta.centre_hz
        ):
            continue
        data = read_meta(document, sequential=True, allow_missing_data=True)
        if datetime.fromisoformat(data.start) != datetime.fromisoformat(meta.start):
            continue
        if (
            data.rate_hz < minimum_rate
            or data.rate_hz * extra.get("step", 0) != meta.rate_hz
            or data.format != "ci16_le"
        ):
            continue
        width = extra.get("flat_width_hz", 0)
        if 2 * abs(cut["hz"] - data.centre_hz) + cut["width"] > width:
            continue
        data = replace(data, scale=float(extra["scale"]), usable_hz=int(width))
        try:
            mode = (document.parent / data.file).stat().st_mode
        except FileNotFoundError:
            continue
        if S_ISREG(mode):
            choices.append((document, data))
    return min(choices, key=lambda v: v[1].rate_hz, default=None)


def bytes_needed(path: Path, meta: Meta, cut: dict) -> int:
    data = path.parent / meta.file
    if data.suffix == ".zst":
        if not meta.frames:
            return data.stat().st_size
        start = int(cut["start"])
        stop = math.ceil(cut["stop"])
        return (
            meta.frames[stop] if stop < len(meta.frames) else data.stat().st_size
        ) - meta.frames[start]
    return (
        round(cut["stop"] * meta.rate_hz) - round(cut["start"] * meta.rate_hz)
    ) * meta.sample_bytes


class ReplayReads:
    """Keep one forward zstd stream and at most half a second of raw overlap."""

    def __init__(self) -> None:
        self._source: tuple[Path, Meta] | None = None
        self._stream: zstd.ZstdFile | None = None
        self._tail = b""

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()
        self._source = None
        self._stream = None
        self._tail = b""

    def blocks(self, data: Path, meta: Meta, first: int, stop: int, hop: int) -> Iterator[bytes]:
        size = meta.sample_bytes
        start, end = first * size, stop * size
        if start < 0:
            raise ValueError("negative cut start")
        stream = self._stream
        if (
            stream is None
            or self._source != (data, meta)
            or start < stream.tell() - len(self._tail)
        ):
            self.close()
            self._stream = stream = zstd.ZstdFile(data, "rb")
            self._source = (data, meta)
        pos = stream.tell()
        if start > pos:
            pos = stream.seek(start)
            self._tail = b""
            if pos != start:
                raise ValueError("incomplete compressed cut")
        cached_from = pos - len(self._tail)
        keep_from = max(start, end - (meta.rate_hz // 2) * size)
        tail = bytearray()
        step = hop * size
        for i in range(start, end, step):
            j = min(i + step, end)
            # Stitch cached bytes at the cursor without changing the cut's block boundaries.
            raw = self._tail[i - cached_from : min(j, pos) - cached_from] if i < pos else b""
            if j > pos:
                raw += stream.read(j - max(i, pos))
            if len(raw) != j - i:
                raise ValueError("incomplete compressed cut")
            if end > pos and j > keep_from:
                tail.extend(raw[max(0, keep_from - i) :])
            yield raw
        if end > pos:
            self._tail = bytes(tail)


def recut(path: Path, packed: dict, replay: ReplayReads | None = None) -> Channel:
    """Restore one cut with its own filter, optionally sharing raw prefix reads."""
    from dataclasses import replace

    from airsweeper.model import Span
    from airsweeper.sigmf import DTYPES, _normalise

    from .stream import Tuning, windows

    name = packed["name"]
    if len(name) != 64 or any(c not in "0123456789abcdef" for c in name):
        raise ValueError("invalid interval")
    src = Meta(**packed["input_meta"])
    minimum_rate = max(packed["rate"], packed.get("minimum_rate", 0))
    if src.rate_hz < minimum_rate:
        raise ValueError("insufficient sample rate for cut")
    data = path.parent / src.file
    first = round(packed["start"] * src.rate_hz)
    stop = round(packed["stop"] * src.rate_hz)

    def blocks():
        hop = src.rate_hz // 10
        if data.suffix == ".zst" and not src.frames:
            with closing(ReplayReads()) if replay is None else nullcontext(replay) as reader:
                for raw in reader.blocks(data, src, first, stop, hop):
                    yield _normalise(np.frombuffer(raw, DTYPES[src.format]).astype(np.float32), src)
        else:
            with Reader(path.parent, src) as reader:
                for i in range(first, stop, hop):
                    yield reader.read(i, min(stop - i, hop))

    tune = Tuning(packed["hz"], packed["width"])
    parts = []
    for _, _, ch, _ in windows(path, src, {tune}, blocks=blocks(), minimum={tune: minimum_rate}):
        skip = max(0, sum(len(v) for v in parts) - round(ch.times[0].start * ch.rate_hz))
        parts.append(ch.iq[skip:])
    if not parts:
        raise ValueError("empty recording range")
    iq = np.concatenate(parts)
    if len(iq) != round((stop - first) * ch.rate_hz / src.rate_hz):
        raise ValueError("incomplete recording range")
    times = (Span(packed["start"], packed["stop"]),)
    candidate = replace(ch.candidate, spans=times, peak_db=packed["peak"], snr_db=packed["mean"])
    result = Channel(candidate, ch.rate_hz, iq, times, packed["noise"])
    quantise(result)
    return result
