"""Durable decoder batches. Replay the bank to rebuild histories and unfinished calls."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

from .progress import write

_current: ContextVar[tuple[sqlite3.Connection, Path] | None] = ContextVar(
    "checkpoint", default=None
)


def path(work):
    root = work.folder / ".unfinished"
    if pin := os.environ.get("AIRSWEEPER_HARVEST_PIN"):
        root = root / hashlib.sha256(pin.encode()).hexdigest()
    return root / hashlib.sha256(os.fsencode(work.path)).hexdigest()


def discard(work):
    if work.checkpoint and not work.saved and path(work).is_dir():
        shutil.rmtree(path(work))


@contextmanager
def staging(work):
    if not work.checkpoint or work.saved:
        with tempfile.TemporaryDirectory(dir=work.folder) as folder:
            yield Path(folder)
        return
    from .decode import build

    root = path(work)
    base = work.folder / ".unfinished"
    base.mkdir(mode=0o700, exist_ok=True)
    if base.is_symlink():
        raise ValueError("unexpected checkpoint link")
    root.parent.mkdir(mode=0o700, exist_ok=True)
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.parent.is_symlink():
        raise ValueError("unexpected checkpoint link")
    key = hashlib.sha256(
        repr(
            (
                work.stamp,
                work.meta,
                work.requests,
                work.gated,
                work.audit,
                work.retain,
                work.protected,
                work.cache_types,
                work.cache_limit,
                [(r.decoder, build(r.decoder)) for r in work.requests],
            )
        ).encode()
    ).hexdigest()
    config = root / "settings.json"
    if config.exists():
        if json.loads(config.read_bytes()) != {"key": key}:
            raise ValueError("recording, settings or readers changed since interruption")
    else:
        write(config, {"key": key})
    with closing(sqlite3.connect(root / "windows.db")) as db:
        db.execute("pragma journal_mode=wal")
        db.execute(
            "create table if not exists batches(key text primary key, result text) without rowid"
        )
        current = _current.set((db, root))
        try:
            yield root
        finally:
            _current.reset(current)


def submit(pool, run, *args, **kwargs):
    """Use the same journal without sharing a connection between threads."""
    current = _current.get()
    root = current[1] if current else None

    def read():
        if root is None:
            return run(*args, **kwargs)
        with closing(sqlite3.connect(root / "windows.db")) as db:
            token = _current.set((db, root))
            try:
                return run(*args, **kwargs)
            finally:
                _current.reset(token)

    return pool.submit(read)


def capture(channel, mode, run, *, extra=None):
    """Store the reader's output before per-window ownership edits it.

    Guard samples are included in the identity. PCM from a complete voice
    batch stays private in staging and re-enters the normal call assembler.
    """
    current = _current.get()
    if current is None:
        return run()
    db, root = current
    key = hashlib.sha256(
        repr(
            (
                channel.candidate.centre_hz,
                channel.candidate.width_hz,
                channel.rate_hz,
                channel.times,
                mode,
            )
        ).encode()
    )
    iq = channel.iq
    key.update(memoryview(iq).cast("B"))
    extra_iq = extra.iq if extra is not None else None
    shared = extra_iq is iq
    if extra_iq is not None and not shared:
        key.update(memoryview(extra_iq).cast("B"))
    # A shared buffer gets a new key, not the old key for absent context.
    # Old shared-buffer windows are decoded again; other keys are unchanged.
    name = ("shared:" if shared else "") + key.hexdigest()
    previous = db.execute("select result from batches where key=?", (name,)).fetchone()
    if previous:
        rows, media = json.loads(previous[0])
        if all(valid(root / item[0], item[1]) for item in media):
            events, counts = rows
            return [(kind, row) for kind, row in events], tuple(counts) if counts else None
    answer = run()
    media = []
    for kind, row in answer[0]:
        if kind == "calls" and row.get("file"):
            file = root / "audio" / row["file"]
            with file.open("rb") as source:
                os.fsync(source.fileno())
                media.append(
                    (str(file.relative_to(root)), hashlib.file_digest(source, "sha256").hexdigest())
                )
        if isinstance(row.get("decoded"), dict) and row["decoded"].get("file"):
            return answer
    try:
        value = json.dumps((answer, media), allow_nan=False)
    except ValueError, TypeError:
        # Optional readers may return values with no lossless JSON form.
        # Re-run those readers after an interruption.
        return answer
    with db:
        db.execute("insert or replace into batches values(?,?)", (name, value))
    return answer


def valid(file, expected):
    if file.is_symlink() or not file.is_file():
        return False
    with file.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == expected
