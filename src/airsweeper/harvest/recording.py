"""One short-lived process owns both decoding and saving a recording."""

import fcntl
import importlib
import json
import mmap
import os
import shutil
import sys
import tempfile
import time
from contextlib import nullcontext, suppress
from dataclasses import replace
from pathlib import Path

from airsweeper import telemetry

from . import bundles, decode, parse, progress, store


def hook(spec):
    module, name = spec.split(":")
    return getattr(importlib.import_module(module), name)


def prepare(cfg, entry, folder):
    """Keep original paths as identity. An optional context manager stages the same paths."""
    os.environ.update(cfg.get("env", {}))
    os.environ.update(
        HARVEST_PLAN=str(folder.parent / "input.jsonl"),
        HARVEST_OUTPUT=str(folder),
        HARVEST_SLOTS=str(cfg["copy_slots"]),
        AIRSWEEPER_SENSOR_WORKERS=str(entry.get("sensor_workers", 1)),
        AIRSWEEPER_HARVEST_NODE=cfg["node"],
    )
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    return hook(cfg["input"])(entry, cfg) if cfg.get("input") else nullcontext()


def record(cfg, entry, folder, target, *, journal=None):
    """Use the ordinary recording contract without sending large Python results over IPC."""
    processor = hook(cfg["processor"]) if cfg.get("processor") else decode.scan
    source = Path(entry["metadata"])
    requests = parse(entry["channels"])
    folder.mkdir(mode=0o700)
    for name in ("marks", "checks"):
        (folder / name).mkdir(mode=0o700)
    meta = store.read_meta(source, sequential=True)
    if entry.get("timing") == "parent-only":
        meta = replace(meta, start=entry["parent_start"])
    task = telemetry.start()
    try:
        with store.connect(folder, {"retain": True, "release": cfg["release"]}) as (db, run):
            # Bound the random index working set per short-lived writer.
            db.execute("PRAGMA cache_size=-32768")
            work = store.claim(
                db, source, requests, 0, False, False, folder, True, False, meta=meta
            )
            if work is None:
                raise ValueError("recording has no covered channels")
            task.phase("decode")
            decoding = work
            if journal:
                journal.mkdir(mode=0o700, parents=True, exist_ok=True)
                for name in ("marks", "checks"):
                    (journal / name).mkdir(mode=0o700, exist_ok=True)
                decoding = replace(work, folder=journal, checkpoint=True, raise_scan_errors=True)
            rows, errors, seconds, checksum = processor(decoding, task.token)
            if errors:
                raise ValueError("reader failed")
            if journal:
                for name in ("marks", "checks", "audio"):
                    if (journal / name).is_dir():
                        shutil.copytree(
                            journal / name, folder / name, dirs_exist_ok=True, copy_function=os.link
                        )
            task.phase("write")
            start = time.monotonic()
            store.finish(db, run, work, rows, errors, seconds, checksum)
            with db:
                for ident, audio in db.execute(
                    "SELECT id,mp3 FROM calls WHERE mp3 IS NOT NULL"
                ).fetchall():
                    db.execute(
                        "UPDATE calls SET mp3=? WHERE id=?",
                        (str(target / "audio" / Path(audio).name), ident),
                    )
        bundles.seal(folder)
        task.stage("write", time.monotonic() - start)
    except BaseException as exc:
        task.finish(error=exc)
        raise
    task.finish(seconds=seconds)


def execute(root: Path):
    """Recover a sealed spool without reading the input or re-running a decoder."""
    spec = progress.read(root / "attempt.json")
    cfg = spec["settings"]
    target = Path(spec["target"])
    entry = json.loads((root / "input.jsonl").read_bytes())
    folder = root / "result"
    with (root / "clock").open("w+b") as out:
        out.truncate(16)
        decode._clock = memoryview(mmap.mmap(out.fileno(), 16)).cast("d")
    if not (folder / "manifest.json").exists():
        with prepare(cfg, entry, folder):
            telemetry.init(
                "radio-harvest",
                instance=f"worker-{spec['slot']}",
                source=__file__,
                decoders=set(decode.registry()) | decode.EXTRA,
            )
            journal = root.parent / "marks" / str(spec["lease"]["ordinal"]) / "result"
            journal.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (journal.parent / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                record(cfg, entry, folder, target, journal=journal)
    while True:
        try:
            digest = bundles.publish(folder, target, cfg["result_floor_bytes"])
            progress.write(
                root / "receipt.json",
                {
                    "digest": digest,
                    "published": sum(p.stat().st_size for p in bundles.files(folder))
                    + (folder / "manifest.json").stat().st_size,
                    "fetched": entry.get("fetch_bytes", 0),
                },
            )
            return
        except OSError:
            print("Waiting for result storage", file=sys.stderr, flush=True)
            time.sleep(10)


def references(cfg, *, build=False):
    """Reference pieces use the production reader and are separate from the queue."""
    from .leases import PlanError, read_plan

    plan, entries = read_plan(Path(cfg["reference_plan"]), cfg["release"])
    base = Path(cfg["reference_results"])
    path = base / "answers.json"
    if build:
        base.mkdir(mode=0o700, parents=True, exist_ok=False)
        answers = {"plan": plan, "digests": [], "arithmetic": bundles.arithmetic()}
    else:
        answers = progress.read(path)
        if (
            answers.get("plan") != plan
            or len(answers["digests"]) != len(entries)
            or answers.get("arithmetic") != bundles.arithmetic()
        ):
            raise ValueError("wrong reference set or arithmetic")
    spool = Path(cfg["spool"])
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    for i, entry in enumerate(entries, 1):
        if shutil.disk_usage(spool).free <= cfg["floor_bytes"] + cfg.get("reserve_bytes", 0):
            raise PlanError(f"reference {i} disk floor")
        tmp = Path(tempfile.mkdtemp(dir=spool, prefix=f"reference-{i}-"))
        stage = "prepare"
        detail = None
        try:
            folder = tmp / "result"
            progress.write(folder.parent / "input.jsonl", entry)
            target = base / str(i)
            with prepare(cfg, entry, folder):
                stage = "decode"
                record(cfg, entry, folder, target)
            stage = "audit"
            digest = bundles.audit_hash(folder)
            if build:
                stage = "publish"
                bundles.publish(folder, target, cfg["result_floor_bytes"])
                answers["digests"].append(digest)
            elif answers["digests"][i - 1] != digest:
                stage = "comparison unavailable"
                detail = bundles.difference(target, folder)
        except Exception:  # noqa: BLE001 - private paths and received content must stay local
            raise PlanError(f"reference {i} {stage}") from None
        if detail is not None:
            raise PlanError(f"reference {i} {detail}")
        shutil.rmtree(tmp)
    if build:
        progress.write(path, answers)
        bundles.sync_folder(base)


def failure_report(error):
    """Keep source locations locally. Arbitrary exception text can contain received data."""
    detail = telemetry._failure(error)
    message = detail["exception.message"]
    if (
        len(error.args) == 1
        and type(error.args[0]) is str
        and error.args[0]
        in {
            "expected HZ:WIDTH:DETECTOR",
            "recording has no covered channels",
            "reader failed",
            "incomplete reader batch",
            "incomplete audio batch",
            "unexpected source passes",
            "bounded window incomplete",
            "recording, settings or readers changed since interruption",
        }
    ):
        message = error.args[0]
    return {
        "error": type(error).__name__,
        "message": message,
        "traceback": detail["exception.stacktrace"],
    }


if __name__ == "__main__":
    oom = Path("/proc/self/oom_score_adj")
    if oom.exists():
        with suppress(OSError):
            oom.write_text("800")
    launch = Path(sys.argv[1])
    try:
        execute(launch)
    except Exception as error:  # noqa: BLE001 - save sanitised diagnostics locally
        progress.write(launch / "error.json", failure_report(error))
        sys.exit(1)
