"""Reading and writing recordings: SigMF metadata, plain sample files and our compressed archive.

The archive is a series of zstd frames of one second each, so any second can be read without the rest. Its name ends
in .sigmf-data.zst, which is not part of the SigMF standard; export_pair() writes a standard pair.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from compression import zstd
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import numpy as np
from numpy.typing import NDArray

from airsweeper import __version__

DTYPES = {
    "ci16_le": np.dtype("<i2"),
    "ci8": np.dtype("i1"),
    "cu8": np.dtype("u1"),
    "cf32_le": np.dtype("<f4"),
}
FULL_SCALE = {"ci16_le": 32768.0, "ci8": 128.0, "cu8": 127.5, "cf32_le": 1.0}
LEVEL = 1


class RecordingError(Exception):
    """The files of a recording are damaged or make no sense."""


@dataclass(frozen=True, slots=True)
class Meta:
    """What the .sigmf-meta file of a recording says."""

    name: str
    format: str
    rate_hz: int
    centre_hz: int
    samples: int
    start: str  # ISO 8601, UTC
    file: str
    radio: str = "import"
    usable_hz: int = 0
    gain: float | None = None
    dropped: int | None = None  # samples lost while recording; None if nobody checked
    gaps: tuple[
        tuple[int, int], ...
    ] = ()  # where: place in the file, and how many are missing there
    pass_name: str = ""
    visit: int = 0
    part: int = 0
    synthetic: bool = False
    removed: bool = False
    scale: float = 1.0  # stored value = round(original value x scale)
    scale_reason: str = ""
    full_scale: float = 0.0  # of the original values
    frames: tuple[int, ...] = ()  # byte offsets of the zstd frames; empty for a plain file

    @property
    def seconds(self) -> float:
        return self.samples / self.rate_hz

    @property
    def sample_bytes(self) -> int:
        return 2 * DTYPES[self.format].itemsize


def recording_name(start: datetime, centre_hz: int, radio: str) -> str:
    """The time goes down to a millisecond, because short captures of one frequency can follow within a second."""
    at = start.astimezone(UTC)
    return f"{at:%Y%m%dT%H%M%S}{at.microsecond // 1000:03d}Z_{round(centre_hz / 1000)}_{radio}"


def meta_path(folder: Path, name: str) -> Path:
    return folder / f"{name}.sigmf-meta"


def write_meta(folder: Path, meta: Meta, annotations: Sequence[Mapping[str, Any]] = ()) -> None:
    """Replace the metadata file in one step. This is the moment a change takes effect."""
    extra = {
        "airsweeper:file": meta.file,
        "airsweeper:radio": meta.radio,
        "airsweeper:usable_hz": meta.usable_hz,
        "airsweeper:gain": meta.gain,
        "airsweeper:dropped": meta.dropped,
        "airsweeper:gaps": [list(gap) for gap in meta.gaps] or None,
        "airsweeper:pass": meta.pass_name,
        "airsweeper:visit": meta.visit,
        "airsweeper:part": meta.part,
        "airsweeper:synthetic": meta.synthetic,
        "airsweeper:removed": meta.removed,
        "airsweeper:scale": meta.scale,
        "airsweeper:scale_reason": meta.scale_reason,
        "airsweeper:full_scale": meta.full_scale or FULL_SCALE[meta.format],
        "airsweeper:frames": list(meta.frames),
        "airsweeper:samples": meta.samples,
    }
    document = {
        "global": {
            "core:datatype": meta.format,
            "core:sample_rate": meta.rate_hz,
            "core:version": "1.2.0",
            "core:num_channels": 1,
            "core:recorder": f"airsweeper {__version__}",
            "core:extensions": [
                {"name": "airsweeper", "version": "1.0.0", "optional": True},
            ],
            **{key: value for key, value in extra.items() if value is not None},
        },
        "captures": [
            {
                "core:sample_start": 0,
                "core:frequency": meta.centre_hz,
                "core:datetime": meta.start,
            }
        ],
        "annotations": list(annotations),
    }
    target = meta_path(folder, meta.name)
    temporary = target.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(target)
    sync_folder(folder)


def sync_folder(folder: Path) -> None:
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def read_meta(path: Path, *, sequential: bool = False, allow_missing_data: bool = False) -> Meta:
    """Read a single capture. Sequential imports allow unindexed zstd with unknown length.

    When inspecting candidate sidecars, allow missing data to leave an inferred length at zero.
    The caller must check that the resolved sample file is present before using the capture.
    """
    name = path.name.removesuffix(".sigmf-meta")
    try:
        document = json.loads(path.read_text("utf-8"))
        info: dict[str, Any] = document["global"]
        capture: dict[str, Any] = document["captures"][0]
        format_ = str(info["core:datatype"])
        rate = round(float(info["core:sample_rate"]))
        centre = round(float(capture["core:frequency"]))
    except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
        raise RecordingError(f"{path.name}: not a usable SigMF file ({error})") from error
    if len(document["captures"]) != 1:
        raise RecordingError(f"{path.name}: only recordings with one capture are supported")
    if info.get("core:num_channels", 1) != 1:
        raise RecordingError(f"{path.name}: only recordings with one channel are supported")
    if format_ not in DTYPES:
        raise RecordingError(f"{path.name}: sample format {format_} is not supported")
    if not 1000 <= rate <= 1_000_000_000 or centre < 0:
        raise RecordingError(f"{path.name}: impossible sample rate or frequency")
    file_name = str(info.get("airsweeper:file", f"{name}.sigmf-data"))
    if "/" in file_name or "\\" in file_name or file_name.startswith("."):
        raise RecordingError(f"{path.name}: the sample file must be in the same folder")
    data = path.parent / file_name
    if sequential and not data.exists() and not file_name.endswith(".zst"):
        data = data.with_name(file_name + ".zst")
        file_name = data.name
    samples = info.get("airsweeper:samples")
    if samples is None:
        if not allow_missing_data and not data.exists():
            raise RecordingError(f"{file_name} is missing")
        samples = 0
        if not (sequential and file_name.endswith(".zst")):
            try:
                samples = data.stat().st_size // (2 * DTYPES[format_].itemsize)
            except FileNotFoundError:
                if not allow_missing_data:
                    raise
    return Meta(
        name=name,
        format=format_,
        rate_hz=rate,
        centre_hz=centre,
        samples=int(samples),
        start=str(capture.get("core:datetime", "1970-01-01T00:00:00Z")),
        file=file_name,
        radio=str(info.get("airsweeper:radio", "import")),
        usable_hz=int(info.get("airsweeper:usable_hz", 0)),
        gain=info.get("airsweeper:gain"),
        dropped=info.get("airsweeper:dropped"),
        gaps=tuple((int(at), int(count)) for at, count in info.get("airsweeper:gaps", ())),
        pass_name=str(info.get("airsweeper:pass", "")),
        visit=int(info.get("airsweeper:visit", 0)),
        part=int(info.get("airsweeper:part", 0)),
        synthetic=bool(info.get("airsweeper:synthetic", False)),
        removed=bool(info.get("airsweeper:removed", False)),
        scale=float(info.get("airsweeper:scale", 1.0)),
        scale_reason=str(info.get("airsweeper:scale_reason", "")),
        full_scale=float(info.get("airsweeper:full_scale", FULL_SCALE[format_])),
        frames=tuple(int(offset) for offset in info.get("airsweeper:frames", ())),
    )


def sequential_blocks(
    folder: Path,
    meta: Meta,
    size: int,
    on_bytes: Callable[[bytes], None] | None = None,
    on_disk: Callable[[bytes], None] | None = None,
    *,
    job=None,
) -> Iterator[NDArray[np.complex64]]:
    """Read one plain or concatenated zstd stream and check its declared length at EOF."""
    path = folder / meta.file
    total = 0

    class Input(io.BufferedReader):
        # The slicer identifies the stored stream, while the event store uses
        # the unpacked samples. Collect both identities during the same read.
        def read(self, size=-1):
            if job is None:
                data = super().read(size)
            else:
                with job.input_read():
                    data = super().read(size)
            if on_disk and data:
                on_disk(data)
            return data

    with ExitStack() as stack:
        raw = stack.enter_context(Input(io.FileIO(path, "rb")))
        stream = stack.enter_context(zstd.open(raw, "rb")) if path.suffix == ".zst" else raw
        while chunk := stream.read(size * meta.sample_bytes):
            if on_bytes is not None:
                on_bytes(chunk)
            if len(chunk) % meta.sample_bytes:
                raise RecordingError("incomplete final sample")
            values = np.frombuffer(chunk, DTYPES[meta.format]).astype(np.float32)
            total += len(values) // 2
            yield _normalise(values, meta)
    if not total or (meta.samples and total != meta.samples):
        raise RecordingError("sample count does not match metadata")


def _normalise(values: NDArray[np.float32], meta: Meta) -> NDArray[np.complex64]:
    if meta.format == "cu8":
        values -= 127.5
    values *= 1.0 / (meta.scale * (meta.full_scale or FULL_SCALE[meta.format]))
    return values.view(np.complex64)


class Reader:
    """Random access to the samples of one recording, as complex64 with full scale at 1.0."""

    def __init__(self, folder: Path, meta: Meta) -> None:
        self.meta = meta
        self.folder = folder
        self._path = folder / meta.file
        self._cached: tuple[int, NDArray[Any]] | None = None
        try:
            size = self._path.stat().st_size
        except OSError as error:
            raise RecordingError(f"{meta.file} is missing") from error
        if not meta.frames and size < meta.samples * meta.sample_bytes:
            raise RecordingError(f"{meta.file} is shorter than its metadata says")
        self._file = self._path.open("rb")

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _frame(self, index: int) -> NDArray[Any]:
        if self._cached and self._cached[0] == index:
            return self._cached[1]
        offsets = self.meta.frames
        self._file.seek(offsets[index])
        end = offsets[index + 1] if index + 1 < len(offsets) else -1
        packed = self._file.read(end - offsets[index] if end > 0 else -1)
        expected = min(self.meta.rate_hz, self.meta.samples - index * self.meta.rate_hz)
        try:
            data = np.frombuffer(zstd.decompress(packed), DTYPES[self.meta.format])
        except (zstd.ZstdError, ValueError) as error:
            raise RecordingError(f"{self.meta.file}: second {index} is damaged") from error
        if data.size != 2 * expected:
            raise RecordingError(f"{self.meta.file}: second {index} has the wrong length")
        self._cached = (index, data)
        return data

    def raw(self, start: int, count: int) -> NDArray[Any]:
        """Stored values, I and Q interleaved. Short at the end of the recording."""
        start = max(0, start)
        count = max(0, min(count, self.meta.samples - start))
        if not self.meta.frames:
            self._file.seek(start * self.meta.sample_bytes)
            data = np.frombuffer(
                self._file.read(count * self.meta.sample_bytes), DTYPES[self.meta.format]
            )
            if data.size != 2 * count:
                raise RecordingError(f"{self.meta.file} ended early")
            return data
        rate = self.meta.rate_hz
        parts = []
        while count > 0:
            index, offset = divmod(start, rate)
            taken = min(count, rate - offset)
            parts.append(self._frame(index)[2 * offset : 2 * (offset + taken)])
            start += taken
            count -= taken
        if not parts:
            return np.empty(0, DTYPES[self.meta.format])
        return parts[0] if len(parts) == 1 else np.concatenate(parts)

    def read(self, start: int, count: int) -> NDArray[np.complex64]:
        values = self.raw(start, count).astype(np.float32)
        return _normalise(values, self.meta)

    def blocks(self, size: int) -> Iterator[NDArray[np.complex64]]:
        for start in range(0, self.meta.samples, size):
            yield self.read(start, size)


def choose_scale(reader: Reader, noise_rms: float) -> tuple[float, str]:
    """Pick the factor from 16 to 8 bits. noise_rms is the quiet floor of one of I or Q, full scale 1.0.

    The floor must keep enough steps that rounding adds almost nothing, and strong bursts must not clip.
    """
    floor = noise_rms * reader.meta.full_scale if reader.meta.full_scale else noise_rms * 32768.0
    if floor < 3.0:
        return 0.0, "the quiet floor is already under 3 steps"
    block = max(1, reader.meta.rate_hz // 20)
    worst = {6.0: 0.0, 3.0: 0.0}
    for start in range(0, reader.meta.samples, block):
        values = np.abs(reader.raw(start, block).astype(np.int32))
        if values.max(initial=0) * 3.0 / floor <= 127:
            if values.max(initial=0) * 6.0 / floor > 127:
                worst[6.0] = max(worst[6.0], float(np.mean(values * (6.0 / floor) > 127)))
            continue
        for steps, before in worst.items():
            worst[steps] = max(before, float(np.mean(values * (steps / floor) > 127)))
    for steps, clipped in worst.items():
        if clipped <= 1e-4:
            return steps / floor, f"the quiet floor is kept at {steps:.0f} steps"
    return 0.0, "strong signals would clip in 8 bits"


def archive(folder: Path, meta: Meta, noise_rms: float, lossless: bool) -> Meta:
    """Compress a plain recording, check it, and switch the metadata over to it."""
    if meta.frames:
        return meta
    scale, reason = 0.0, "lossless storage is on"
    with Reader(folder, meta) as reader:
        if meta.format == "ci16_le" and not lossless:
            scale, reason = choose_scale(reader, noise_rms)
        elif meta.format != "ci16_le":
            reason = "stored as recorded"
        target = f"{meta.name}.sigmf-data.zst"
        temporary = folder / f"{target}.tmp"
        frames: list[int] = []
        sums: list[int] = []
        with temporary.open("wb") as out:
            for start in range(0, meta.samples, meta.rate_hz):
                values = reader.raw(start, meta.rate_hz)
                if scale:
                    scaled = np.rint(values.astype(np.float32) * np.float32(scale))
                    values = np.clip(scaled, -127, 127).astype(np.int8)
                raw = values.tobytes()
                frames.append(out.tell())
                sums.append(hash(raw))
                out.write(zstd.compress(raw, LEVEL))
            out.flush()
            os.fsync(out.fileno())
    packed = replace(
        meta,
        file=target,
        format="ci8" if scale else meta.format,
        full_scale=meta.full_scale or FULL_SCALE[meta.format],
        scale=scale or 1.0,
        scale_reason=reason,
        frames=tuple(frames),
    )
    with Reader(folder, replace(packed, file=temporary.name)) as check:
        for index, expected in enumerate(sums):
            if hash(check.raw(index * meta.rate_hz, meta.rate_hz).tobytes()) != expected:
                raise RecordingError(f"{target}: second {index} did not read back as written")
    temporary.replace(folder / target)
    write_meta(folder, packed)
    return packed


def export_pair(
    reader: Reader, folder: Path, name: str, annotations: Sequence[Mapping[str, Any]] = ()
) -> Meta:
    """Write a recording as a standard, uncompressed SigMF pair."""
    folder.mkdir(parents=True, exist_ok=True)
    if folder.samefile(reader.folder):
        raise RecordingError("a copy cannot go in the folder that holds the recording")
    meta = replace(reader.meta, name=name, file=f"{name}.sigmf-data", frames=())
    with (folder / meta.file).open("wb") as out:
        for start in range(0, meta.samples, meta.rate_hz):
            out.write(reader.raw(start, meta.rate_hz).tobytes())
    write_meta(folder, meta, annotations)
    return meta


def write_iq(folder: Path, meta: Meta, iq: NDArray[np.complex64]) -> Meta:
    """Write samples held in memory as a plain recording in meta.format."""
    folder.mkdir(parents=True, exist_ok=True)
    full = FULL_SCALE[meta.format]
    values = iq.astype(np.complex64, copy=False).view(np.float32)
    if meta.format == "cu8":
        data = np.clip(np.rint(values * full + 127.5), 0, 255).astype(np.uint8)
    elif meta.format == "cf32_le":
        data = values.astype("<f4")
    else:
        limit = full - 1
        data = np.clip(np.rint(values * full), -limit, limit).astype(DTYPES[meta.format])
    meta = replace(meta, samples=iq.size, full_scale=full, file=f"{meta.name}.sigmf-data")
    with (folder / meta.file).open("wb") as out:
        out.write(data.tobytes())
        out.flush()
        os.fsync(out.fileno())
    write_meta(folder, meta)
    return meta
