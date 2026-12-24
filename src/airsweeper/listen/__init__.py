"""Offline, explicit opt-in export. Never invoked by the recorder or analysis worker."""

from __future__ import annotations

import csv
import errno
import fcntl
import hashlib
import json
import os
import shlex
import shutil
import tempfile
import wave
from collections.abc import Generator, Sequence
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from airsweeper import diagnostics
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
        if os.fstat(fd).st_mode & 0o077:
            raise ValueError(
                f"output folder must be private, run chmod 700 -- {shlex.quote(str(out))}"
            )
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


@dataclass
class Batch:
    """One recording interval on one frequency, including silent intervals."""

    calls: list[dict] = field(default_factory=list)
    positions: list[dict] = field(default_factory=list)
    retry: list[int] = field(default_factory=list)


def _key(cut: Cut, hz: int, mode: str, codec: str) -> str:
    info = cut.data.stat()
    settings = (cut, info.st_size, info.st_mtime_ns, hz, mode, codec)
    return hashlib.sha256(repr(settings).encode()).hexdigest()


def _worker(
    parent: dict | None,
    cut: Cut,
    hz: int,
    path: Path,
    mode: str,
    codec: str,
    decoder: Decoder,
    previous: Batch | None,
) -> Batch:
    if not parent:
        return _channel(cut, hz, path, mode, codec, decoder, previous)
    with diagnostics.operation(None, parent, "worker") as active, diagnostics.phase("decode"):
        batch = _channel(cut, hz, path, mode, codec, decoder, previous)
        if active:
            active.job.rows(len(batch.calls) + len(batch.positions))
            if batch.retry:
                active.error = "ExitCode"
                active.reported = True
        return batch


def _channel(
    cut: Cut, hz: int, path: Path, mode: str, codec: str, decoder: Decoder, previous: Batch | None
) -> Batch:
    batch = Batch()
    calls, positions = batch.calls, batch.positions
    if not path.stat().st_size:
        return batch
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

    if previous is None and mode in ("auto", "aprs"):
        for start, stop in stretches(iq):
            for fix in aprs(iq[start:stop]):
                position(fix, start)
    if mode == "aprs":
        return batch
    for tx in transmissions(iq, mode):
        if previous is not None and tx.first not in previous.retry:
            continue
        nc, np_before = len(calls), len(positions)
        try:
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
                    if call.encrypted:
                        diagnostics.log("skip", "Encrypted")
                    with diagnostics.phase("encode"):
                        file = _encode(folder, call, when, hz, tx.mode, codec, len(calls))
                    if file:
                        target = path.parent / file
                        suffix = 0
                        while target.exists() or (path.parent.parent / target.name).exists():
                            suffix += 1
                            target = target.with_name(f"{Path(file).stem}_{suffix}.{codec}")
                        (folder / file).rename(target)
                        file = target.name
                    signal = iq[
                        call.sample : min(tx.stop, call.sample + round(call.seconds * RATE))
                    ]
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
        except (ValueError, wave.Error, EOFError, FileNotFoundError) as error:
            diagnostics.failure(error)
            # Drop partial results from this decoder run. Its diagnostics may contain speech data.
            for row in calls[nc:]:
                if row["file"]:
                    (path.parent / row["file"]).unlink(missing_ok=True)
            del calls[nc:]
            del positions[np_before:]
            batch.retry.append(tx.first)
            calls.append(
                {
                    "utc": (cut.start + timedelta(seconds=tx.onset / RATE)).isoformat(),
                    "seconds": (tx.stop - tx.onset) / RATE,
                    "frequency_hz": hz,
                    "mhz": f"{hz / 1e6:.6f}",
                    "mode": MODES.get(tx.mode, tx.mode),
                    "status": "failed",
                    "receiver": _csv_text(cut.receiver),
                    "recording": _csv_text(cut.data.name),
                    "encrypted": None,
                    "file": "",
                }
            )
    return batch


STATE = ".listen.jsonl"
REPORTS = ("calls.jsonl", "calls.csv", "positions.jsonl", "positions.geojson")


def _resume(out: Path) -> dict[str, Batch]:
    if not (out / STATE).is_file():
        if any((out / name).exists() for name in REPORTS):
            raise ValueError("existing reports have no listen checkpoint")
        return {}
    batches = {}
    with (out / STATE).open() as stream:
        for line in stream:
            key, calls, positions, retry = json.loads(line)
            batches[key] = Batch(calls, positions, retry)
    return batches


def _publish(work: Path, out: Path, batches: dict[str, Batch]) -> None:
    # Commit the audio and compact checkpoint first. A new run can rebuild
    # all four public views if interrupted between their individual renames.
    for file in work.iterdir():
        if file.suffix in (".mp3", ".aac"):
            file.chmod(0o600)
            os.link(file, out / file.name)
            file.unlink()
    with (work / STATE).open("w") as stream:
        for key, batch in batches.items():
            print(
                json.dumps([key, batch.calls, batch.positions, batch.retry], allow_nan=False),
                file=stream,
            )
    (work / STATE).chmod(0o600)
    (work / STATE).replace(out / STATE)
    calls = [row for batch in batches.values() for row in batch.calls]
    positions = [row for batch in batches.values() for row in batch.positions]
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
    for name in REPORTS:
        (work / name).chmod(0o600)
        (work / name).replace(out / name)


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
) -> tuple[int, int, int, int]:
    if min(frequencies) <= 0 or (after and before and after >= before):
        raise ValueError("use positive frequencies and an increasing time interval")
    mode = {name: key for key, name in MODES.items()}.get(mode, mode)
    workers = min(4, os.process_cpu_count() or 1)
    saved = skipped = positions = failed = 0
    with workspace(out.resolve()) as work, ThreadPoolExecutor(workers) as pool:
        if mode != "aprs":
            for program in ("dsd-fme", "ffmpeg") if decoder is None else ("ffmpeg",):
                if not shutil.which(program):
                    diagnostics.log("skip", "MissingTool")
                    raise ValueError(f"{program} is required for digital voice export")
        batches = _resume(out)
        published = False
        unreadable: set[Cut] = set()

        def header(path: Path, ok: bool) -> None:
            nonlocal failed
            key = "header:" + hashlib.sha256(os.fsencode(path)).hexdigest()
            if ok:
                batches.pop(key, None)
                return
            with diagnostics.operation(path.name, diagnostics.token()) as active:
                if active:
                    active.error = "DamagedInput"
                diagnostics.log("skip", "DamagedInput")
            failed += 1
            batches[key] = Batch(
                calls=[
                    {
                        "utc": "",
                        "frequency_hz": None,
                        "status": "failed",
                        "recording": _csv_text(path.name),
                        "file": "",
                    }
                ]
            )

        for cut, wanted in find(
            folder,
            paths,
            sorted(set(frequencies)),
            after,
            before,
            report=header,
            unreadable=unreadable,
        ):
            with diagnostics.operation(cut.data.name, diagnostics.token()) as active:
                pending = wanted
                # Keep a read failure separate from a partially decoded channel.
                # A replacement file gets a new fingerprint but clears the old fault.
                faults = {
                    hz: "input:"
                    + hashlib.sha256(
                        repr((cut.data, cut.start, hz, mode, codec)).encode()
                    ).hexdigest()
                    for hz in wanted
                }
                for key in faults.values():
                    batches.pop(key, None)
                try:
                    keys = {hz: _key(cut, hz, mode, codec) for hz in wanted}
                    pending = [
                        hz for hz, key in keys.items() if key not in batches or batches[key].retry
                    ]
                    if not pending:
                        diagnostics.log("skip", "AlreadyDone")
                        continue
                    with diagnostics.phase("cut"):
                        files = extract(cut, pending, work, max(1, workers - 1))
                except (OSError, ValueError, EOFError, zstd.ZstdError) as error:
                    # An output or scratch failure is fatal for the whole export.
                    if isinstance(error, OSError) and (
                        error.errno in (errno.ENOSPC, errno.EDQUOT)
                        or (error.filename and Path(error.filename) != cut.data)
                    ):
                        raise
                    if active:
                        active.error = error
                    diagnostics.log("skip", "DamagedInput")
                    unreadable.add(cut)
                    for hz in pending:
                        batches[faults[hz]] = Batch(
                            calls=[
                                {
                                    "utc": cut.start.isoformat(),
                                    "frequency_hz": hz,
                                    "mhz": f"{hz / 1e6:.6f}",
                                    "status": "failed",
                                    "recording": _csv_text(cut.data.name),
                                    "receiver": _csv_text(cut.receiver),
                                    "file": "",
                                }
                            ]
                        )
                    failed += len(pending)
                    _publish(work, out, batches)
                    published = True
                    continue
                if active:
                    active.seconds = (
                        files[0].stat().st_size / np.dtype(np.complex64).itemsize / RATE
                    )
                jobs = [
                    pool.submit(
                        _worker,
                        diagnostics.token(),
                        cut,
                        hz,
                        path,
                        mode,
                        codec,
                        decoder or Dsd(),
                        batches.get(keys[hz]),
                    )
                    for hz, path in zip(pending, files, strict=True)
                ]
                for hz, job, path in zip(pending, jobs, files, strict=True):
                    batch = job.result()
                    path.unlink()
                    positions += len(batch.positions)
                    saved += sum(row["status"] == "audio" for row in batch.calls)
                    skipped += sum(row["status"] == "encrypted-skip" for row in batch.calls)
                    failed += len(batch.retry)
                    if batch.retry and active:
                        active.error = "ExitCode"
                        active.reported = True
                    if old := batches.get(keys[hz]):
                        batch.calls.extend(row for row in old.calls if row["status"] != "failed")
                        batch.positions.extend(old.positions)
                    batches[keys[hz]] = batch
                with diagnostics.phase("write"):
                    _publish(work, out, batches)
            published = True
        if not published:
            _publish(work, out, batches)
    return saved, skipped, positions, failed
