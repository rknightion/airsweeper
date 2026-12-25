"""One short-lived process owns both decoding and saving a recording."""

import importlib
import json
import os
import sys
import time
from contextlib import nullcontext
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
    if not cfg["gpu"]:
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    return hook(cfg["input"])(entry, cfg) if cfg.get("input") else nullcontext()


def record(cfg, entry, folder, target):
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
            work = store.claim(
                db, source, requests, 0, False, False, folder, True, False, meta=meta
            )
            if work is None:
                raise ValueError("recording has no covered channels")
            task.phase("decode")
            rows, errors, seconds, checksum = processor(work, task.token)
            if errors:
                raise ValueError("reader failed")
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
    if not (folder / "manifest.json").exists():
        with prepare(cfg, entry, folder):
            telemetry.init(
                "radio-harvest",
                instance=f"worker-{spec['slot']}",
                source=__file__,
                decoders=set(decode.registry()) | decode.EXTRA,
            )
            record(cfg, entry, folder, target)
    while True:
        try:
            digest = bundles.publish(folder, target, cfg["result_floor_bytes"])
            progress.write(root / "receipt.json", {"digest": digest})
            return
        except OSError:
            print("Waiting for result storage", file=sys.stderr, flush=True)
            time.sleep(10)


if __name__ == "__main__":
    launch = Path(sys.argv[1])
    try:
        execute(launch)
    except Exception as error:  # noqa: BLE001 - only the exception class may cross the process boundary
        progress.write(launch / "error.json", {"error": type(error).__name__})
        sys.exit(1)
