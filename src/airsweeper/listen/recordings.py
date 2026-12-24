"""Find SigMF pairs and map contiguous pieces to UTC and file sample offsets."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from airsweeper.sigmf import DTYPES, FULL_SCALE
from airsweeper.storage import Folder

META = ".sigmf-meta"


def utc(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise ValueError("use an ISO date and time with Z or a UTC offset")
    return value.astimezone(UTC)


@dataclass(frozen=True)
class Cut:
    data: Path
    start: datetime
    rate: int
    centre: int
    width: int
    datatype: str
    scale: float
    first: int
    stop: int | None
    frames: tuple[int, ...]
    receiver: str = ""
    source_start: str = ""
    source_samples: int | None = None
    source_centre: int | None = None
    checksum: str | None = None
    # Read constraints do not change the identity of a completed export.
    compressed: bool = field(default=False, repr=False)
    known_end: bool = field(default=False, repr=False)

    def recording(self) -> dict:
        return {
            "path": str(self.data.absolute()),
            "hz": self.source_centre or self.centre,
            "fs": self.rate,
            "start": self.source_start or self.start.isoformat(),
            "samples": self.source_samples,
            "seconds": self.source_samples / self.rate if self.source_samples is not None else None,
            "radio": self.receiver,
            "checksum": self.checksum,
        }

    def covers(self, hz: int, required_width: int = 0) -> bool:
        offset = 2 * abs(hz - self.centre)
        if required_width:
            return offset + required_width <= min(self.width, self.rate)
        return offset < self.width


type HeaderStatus = Callable[[Path, bool], None]


def _index(db: sqlite3.Connection, path: Path) -> dict | list[str]:
    stamp = path.stat().st_mtime_ns
    row = db.execute(
        "SELECT value FROM cache WHERE name=? AND stamp=?", (str(path), stamp)
    ).fetchone()
    directory = path.is_dir()
    if row and (directory or "_identity" in json.loads(row[0])):
        value = json.loads(row[0])
    else:
        if directory:
            value = sorted(p.name for p in path.iterdir() if p.name.endswith(META) or p.is_dir())
        else:
            doc = json.loads(path.read_text("utf-8"))
            if (
                not isinstance(doc, dict)
                or not isinstance(doc.get("global"), dict)
                or not doc.get("captures")
                or not all(isinstance(c, dict) for c in doc["captures"])
            ):
                raise ValueError(f"invalid SigMF metadata in {path}")
            # Cache only what the reader needs. Annotations may contain messages.
            info = doc["global"]
            value = {
                k: info[k]
                for k in (
                    "core:datatype",
                    "core:sample_rate",
                    "core:num_channels",
                    "core:dataset",
                    "core:sha512",
                    "airsweeper:file",
                    "airsweeper:removed",
                    "airsweeper:radio",
                    "airsweeper:scale",
                    "airsweeper:full_scale",
                    "airsweeper:samples",
                    "airsweeper:frames",
                    "airsweeper:gaps",
                    "airsweeper:usable_hz",
                )
                if k in info
            }
            value["_identity"] = 1
            value["captures"] = [
                {
                    k: c[k]
                    for k in ("core:datetime", "core:sample_start", "core:frequency")
                    if k in c
                }
                for c in doc["captures"]
            ]
        db.execute(
            "INSERT OR REPLACE INTO cache VALUES (?,?,?)", (str(path), stamp, json.dumps(value))
        )
    return value


def _entries(
    db: sqlite3.Connection, path: Path, seen: set[Path], report: HeaderStatus | None
) -> Iterator[dict]:
    if path in seen:
        return
    seen.add(path)
    try:
        value = _index(db, path)
    except OSError, TypeError, ValueError:
        if report is None:
            raise
        report(path, False)
        return
    if isinstance(value, dict) and not value.get("airsweeper:removed"):
        # A live header succeeds only after find has checked all its captures.
        yield dict(value, path=path)
        return
    # Folders and removed recordings have no captures to report that recovery.
    if report is not None:
        report(path, True)
    if isinstance(value, list):
        for name in value:
            child = path / name
            yield from _entries(db, child.resolve() if child.is_dir() else child, seen, report)


def _cuts(info: dict, after: datetime | None, before: datetime | None) -> Iterator[Cut]:
    path = info["path"]
    name = (
        info.get("airsweeper:file")
        or info.get("core:dataset")
        or path.with_suffix(".sigmf-data").name
    )
    if Path(name).name != name or name.startswith("."):
        raise ValueError("SigMF data must be beside its metadata")
    data = path.with_name(name)
    if not data.exists() and not data.name.endswith(".zst"):
        data = data.with_name(name + ".zst")
    if not data.is_file():
        raise ValueError(f"missing samples for {path}")
    datatype = info["core:datatype"]
    rate = round(info["core:sample_rate"])
    scale = info.get("airsweeper:scale", 1) * (
        info.get("airsweeper:full_scale") or FULL_SCALE[datatype]
    )
    if info.get("core:num_channels", 1) != 1 or not 12000 <= rate <= 1_000_000_000 or not scale > 0:
        raise ValueError(f"unsupported SigMF settings in {path}")
    size = DTYPES[datatype].itemsize * 2
    end = info.get("airsweeper:samples")
    if end is None and not data.name.endswith(".zst"):
        end, tail = divmod(data.stat().st_size, size)
        if tail:
            raise ValueError(f"incomplete sample in {data}")
    if end is not None and (not isinstance(end, int) or end <= 0):
        raise ValueError(f"invalid sample count in {path}")
    width = info.get("airsweeper:usable_hz") or rate
    frames = tuple(info.get("airsweeper:frames", ()))
    if (
        not isinstance(width, (float, int))
        or not 0 < width <= rate
        or any(not isinstance(n, int) or n < 0 for n in frames)
    ):
        raise ValueError(f"invalid data layout in {path}")
    captures = info["captures"]
    gaps = dict(info.get("airsweeper:gaps", ()))
    clock = None
    for i, cap in enumerate(captures):
        first = int(cap.get("core:sample_start", 0))
        last = int(captures[i + 1]["core:sample_start"]) if i + 1 < len(captures) else end
        if first < 0 or (last is not None and last < first):
            raise ValueError(f"bad capture limits in {path}")
        if "core:datetime" in cap:
            clock = utc(cap["core:datetime"])
        if clock is None:
            raise ValueError(f"no recording clock in {path}")
        breaks = sorted(g for g in gaps if first < g and (last is None or g < last))
        for stop in [*breaks, last]:
            clock += timedelta(seconds=gaps.get(first, 0) / rate)
            low = (
                max(first, first + round((after - clock).total_seconds() * rate))
                if after
                else first
            )
            high = stop
            if before:
                limit = first + round((before - clock).total_seconds() * rate)
                high = min(stop, limit) if stop is not None else limit
            if high is None or low < high:
                yield Cut(
                    data.absolute(),
                    clock + timedelta(seconds=(low - first) / rate),
                    rate,
                    round(cap["core:frequency"]),
                    round(width),
                    datatype,
                    scale,
                    low,
                    high,
                    frames,
                    str(info.get("airsweeper:radio", "")),
                    captures[0]["core:datetime"],
                    end,
                    round(captures[0]["core:frequency"]),
                    info.get("core:sha512"),
                    compressed=data.name.endswith(".zst"),
                    known_end=stop is not None,
                )
            if stop is not None:
                clock += timedelta(seconds=(stop - first) / rate)
                first = stop


def find(
    folder: Folder,
    paths: Sequence[Path],
    channels: Sequence[int],
    after: datetime | None,
    before: datetime | None,
    *,
    report: HeaderStatus | None = None,
    unreadable: set[Cut] | None = None,
    required_width: int = 0,
    minimum_width: int = 0,
) -> Iterator[tuple[Cut, list[int]]]:
    """Prefer an existing narrow cut when it covers the whole requested interval."""
    folder.root.mkdir(parents=True, exist_ok=True)
    roots = ([folder.recordings] if folder.recordings.exists() else []) + list(paths)
    cuts = set()
    with closing(sqlite3.connect(folder.root / "listen.sqlite")) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS cache(name TEXT PRIMARY KEY,stamp INTEGER,value TEXT)"
        )
        seen: set[Path] = set()
        for path in roots:
            if not path.is_dir():
                path = path.with_name(
                    path.name.removesuffix(".zst").removesuffix(".sigmf-data").removesuffix(META)
                    + META
                )
            for info in _entries(db, path.absolute(), seen, report):
                try:
                    # Commit an input only when every capture in its header is usable.
                    pieces = set(_cuts(info, after, before))
                except (OSError, KeyError, TypeError, ValueError, OverflowError) as error:
                    if report is None:
                        raise ValueError(
                            f"invalid or unsupported SigMF header in {info['path']}"
                        ) from error
                    report(info["path"], False)
                    continue
                cuts.update(pieces)
                if report is not None:
                    report(info["path"], True)
    if required_width:
        # A cut containing just the centre must not displace a usable wide recording.
        for hz in channels:
            if any(cut.covers(hz) for cut in cuts) and not any(
                cut.covers(hz, required_width) for cut in cuts
            ):
                raise ValueError(f"channel needs {required_width} Hz of usable recording bandwidth")
    covered: dict[int, dict[int, list[tuple[datetime, datetime]]]] = {}
    for cut in sorted(cuts, key=lambda c: (c.rate, c.start, str(c.data), c.first)):
        wanted = []
        for hz in channels:
            if (
                not cut.covers(hz, required_width)
                or 2 * abs(hz - cut.centre) + minimum_width > cut.width
            ):
                continue
            if cut.stop is not None:
                end = cut.start + timedelta(seconds=(cut.stop - cut.first) / cut.rate)
                by_rate = covered.setdefault(hz, {})
                if any(
                    a <= cut.start and b >= end
                    for r, periods in by_rate.items()
                    if r < cut.rate
                    for a, b in periods
                ):
                    continue
            wanted.append(hz)
        if not wanted:
            continue
        yield cut, wanted
        # Only a readable narrow cut can replace the wider recording.
        if cut.stop is None or (unreadable is not None and cut in unreadable):
            continue
        end = cut.start + timedelta(seconds=(cut.stop - cut.first) / cut.rate)
        for hz in wanted:
            periods = covered[hz].setdefault(cut.rate, [])
            if periods and periods[-1][1] >= cut.start:
                periods[-1] = (periods[-1][0], max(end, periods[-1][1]))
            else:
                periods.append((cut.start, end))
