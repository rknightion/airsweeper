"""Offline, explicit opt-in export. Never invoked by the recorder or analysis worker."""

from __future__ import annotations

import csv
import fcntl
import json
import os
import shutil
import tempfile
from collections.abc import Generator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from airsweeper.listen.bank import RATE, extract, stretches
from airsweeper.listen.decoder import Call, Decoder, Dsd, decode, run
from airsweeper.listen.positions import Fix, aprs, embedded
from airsweeper.listen.recordings import Cut, find
from airsweeper.listen.sync import receive, transmissions
from airsweeper.storage import Folder

FIELDS = (
    "utc",
    "mhz",
    "mode",
    "status",
    "seconds",
    "slot",
    "source",
    "destination",
    "receiver",
    "file",
    "recording",
    "headers",
    "encrypted",
    "frequency_hz",
    "dbfs",
    "code",
)
MODES = {"ysf": "fusion", "p25-1": "p25", "p25-2": "p25p2", "x2-tdma": "x2"}


def _csv_text(text: str) -> str:
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


@contextmanager
def workspace(out: Path) -> Generator[Path]:
    """Hold an exclusive lock while cleaning our abandoned scratch and publishing files."""
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(out, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for path in out.glob(".listen-*"):
            if not path.is_symlink() and (path / ".airsweeper-scratch").is_file():
                shutil.rmtree(path)
        with tempfile.TemporaryDirectory(dir=out, prefix=".listen-") as name:
            work = Path(name)
            (work / ".airsweeper-scratch").touch()
            yield work
    finally:
        os.close(fd)


def _encode(
    folder: Path, call: Call, when: datetime, hz: int, mode: str, codec: str, number: int
) -> str:
    if call.encrypted or call.wav is None:
        return ""
    name = f"{when:%Y%m%dT%H%M%S%f}Z_{hz}_{mode}_s{call.slot or 0}_tg{call.talkgroup or 'unknown'}_src{call.source or 'unknown'}_{number}.{codec}"
    options = (
        ["-c:a", "libmp3lame", "-b:a", "32k"]
        if codec == "mp3"
        else ["-c:a", "aac", "-b:a", "32k", "-f", "adts"]
    )
    run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-threads",
            "1",
            "-i",
            str(call.wav),
            "-map_metadata",
            "-1",
            "-ac",
            "1",
            *options,
            name,
        ],
        folder,
        call.seconds,
    )
    if not (folder / name).stat().st_size:
        raise ValueError("ffmpeg produced an empty audio file")
    return name


def _channel(
    cut: Cut, hz: int, path: Path, mode: str, codec: str, decoder: Decoder
) -> tuple[list[dict], list[dict]]:
    calls: list[dict] = []
    positions: list[dict] = []
    if not path.stat().st_size:
        return calls, positions
    iq = np.memmap(path, dtype=np.complex64, mode="r")

    def position(fix: Fix, base: int) -> None:
        when = cut.start + timedelta(seconds=(base + fix.sample) / RATE)
        positions.append(
            {
                "utc": when.isoformat(),
                "frequency_hz": hz,
                "format": fix.protocol,
                "latitude": fix.latitude,
                "longitude": fix.longitude,
            }
        )

    if mode in ("auto", "aprs"):
        for start, stop in stretches(iq):
            for fix in aprs(iq[start:stop]):
                position(fix, start)
    if mode == "aprs":
        return calls, positions
    for tx in transmissions(iq, mode):
        with tempfile.TemporaryDirectory(dir=path.parent) as name:
            folder = Path(name)
            decoded, fixes = decode(decoder, folder, tx, iq)
            if (
                tx.mode == "dmr"
                and not tx.encrypted
                and not any(call.encrypted for call in decoded)
            ):
                for at in range(tx.first, tx.stop, 4 * RATE):
                    data = iq[at : min(tx.stop, at + 5 * RATE)]
                    if data.size >= RATE // 4:
                        for fix in embedded(receive(data)):
                            if fix.sample < 4 * RATE:
                                position(fix, at)
            for fix in fixes:
                position(fix, tx.onset)
            for call in decoded:
                when = cut.start + timedelta(seconds=call.sample / RATE)
                file = _encode(folder, call, when, hz, tx.mode, codec, len(calls))
                if file:
                    target = path.parent / file
                    suffix = 0
                    while target.exists():
                        suffix += 1
                        target = target.with_name(f"{Path(file).stem}_{suffix}.{codec}")
                    (folder / file).rename(target)
                    file = target.name
                signal = iq[call.sample : min(tx.stop, call.sample + round(call.seconds * RATE))]
                power = float(np.mean(np.abs(signal) ** 2)) if signal.size else 0
                calls.append(
                    {
                        "utc": when.isoformat(),
                        "seconds": call.seconds,
                        "frequency_hz": hz,
                        "dbfs": round(10 * np.log10(max(power, 1e-15)), 2),
                        "mhz": f"{hz / 1e6:.6f}",
                        "mode": MODES.get(tx.mode, tx.mode),
                        "status": "encrypted-skip" if call.encrypted else "audio",
                        "receiver": _csv_text(cut.receiver),
                        "recording": _csv_text(cut.data.name),
                        "headers": call.headers,
                        "slot": call.slot,
                        "code": call.code,
                        "destination": call.talkgroup,
                        "source": call.source,
                        "encrypted": call.encrypted,
                        "file": file,
                    }
                )
    return calls, positions


def _publish(work: Path, out: Path, calls: list[dict], positions: list[dict]) -> None:
    for name, rows in (("calls", calls), ("positions", positions)):
        rows.sort(key=lambda row: (row["utc"], row["frequency_hz"]))
        with (work / f"{name}.jsonl").open("w") as stream:
            for row in rows:
                print(json.dumps(row, allow_nan=False), file=stream)
    with (work / "calls.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(calls)
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [fix["longitude"], fix["latitude"]]},
            "properties": {k: fix[k] for k in ("utc", "frequency_hz", "format")},
        }
        for fix in positions
    ]
    (work / "positions.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, allow_nan=False)
    )
    files = [p for p in work.iterdir() if p.is_file() and not p.name.startswith(".")]
    if any((out / file.name).exists() for file in files):
        raise ValueError("output already exists, choose a fresh --out directory")
    for file in files:
        file.chmod(0o600)
        os.link(file, out / file.name)


def listen(
    folder: Folder,
    paths: Sequence[Path],
    out: Path,
    frequencies: Sequence[int],
    mode: str,
    codec: str,
    after: datetime | None,
    before: datetime | None,
    decoder: Decoder | None = None,
) -> tuple[int, int, int]:
    if min(frequencies) <= 0 or (after and before and after >= before):
        raise ValueError("use positive frequencies and an increasing time interval")
    if (out / "calls.jsonl").exists():
        raise ValueError("output already exists, choose a fresh --out directory")
    mode = {name: key for key, name in MODES.items()}.get(mode, mode)
    calls = []
    positions = []
    workers = min(4, os.process_cpu_count() or 1)
    with workspace(out.resolve()) as work, ThreadPoolExecutor(workers) as pool:
        for cut, wanted in find(folder, paths, sorted(set(frequencies)), after, before):
            files = extract(cut, wanted, work, max(1, workers - 1))
            jobs = [
                pool.submit(_channel, cut, hz, path, mode, codec, decoder or Dsd())
                for hz, path in zip(wanted, files, strict=True)
            ]
            for job, path in zip(jobs, files, strict=True):
                heard, fixes = job.result()
                calls.extend(heard)
                positions.extend(fixes)
                path.unlink()
        _publish(work, out, calls, positions)
    encrypted = sum(call["encrypted"] for call in calls)
    return len(calls) - encrypted, encrypted, len(positions)
