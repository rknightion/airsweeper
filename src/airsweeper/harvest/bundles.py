"""Seal a recording on local disk before publishing to a shared result folder."""

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from airsweeper.sigmf import sync_folder

from . import parse, progress, store


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def immutable(path):
    """Read only a closed, checkpointed file, without creating shared memory on a mount."""
    if (
        path.with_name(path.name + "-wal").exists()
        and path.with_name(path.name + "-wal").stat().st_size
    ) or path.with_name(path.name + "-journal").exists():
        raise ValueError("database has a journal")
    return closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True))


def carry_over(path: Path, entries):
    """Keep completed work in a frozen store. Reject ambiguous matches and partial successes."""
    result = {}
    digest = sha(path)
    with immutable(path) as db:
        if db.execute("pragma quick_check").fetchall() != [("ok",)]:
            raise ValueError("damaged prior store")
        if db.execute("pragma foreign_key_check").fetchone():
            raise ValueError("inconsistent prior store")
        by_path = {}
        for source, hz, width, name, state in db.execute(
            "SELECT path,hz,width,decoder,state FROM work"
        ):
            if state == "done":
                by_path.setdefault(source, set()).add((source, hz, width, name))
        ids = {}
        for rid, location in db.execute("SELECT recording,location FROM recording_identity"):
            if location in ids:
                raise ValueError("ambiguous prior recording")
            ids[location] = rid
        for ordinal, entry in enumerate(entries, 1):
            source = Path(entry["metadata"])
            prior = by_path.pop(str(source), None)
            if prior:
                meta = store.read_meta(source, sequential=True)
                requested = {
                    store.key(source, r) for r in parse(entry["channels"]) if r.tuning.covered(meta)
                }
                if requested != prior:
                    raise ValueError(f"partial or changed work at ordinal {ordinal}")
                rid = ids.get(str(source.parent / meta.file))
                if rid is None:
                    raise ValueError(f"unmatched completed recording at ordinal {ordinal}")
                result[ordinal] = (digest, rid)
        if by_path:
            raise ValueError("completed recording outside plan")
    return result


def files(folder):
    yield folder / "harvest.db"
    for name in ("audio", "marks", "checks"):
        yield from sorted(p for p in (folder / name).rglob("*") if p.is_file())


def manifest(folder):
    return {str(p.relative_to(folder)): sha(p) for p in files(folder)}


def seal(folder):
    """Validate SQLite, referenced media and hashes before exposing a completion marker."""
    with immutable(folder / "harvest.db") as db:
        if (
            db.execute("pragma quick_check").fetchall() != [("ok",)]
            or db.execute("pragma foreign_key_check").fetchone()
            or db.execute("SELECT 1 FROM work WHERE state!='done'").fetchone()
            or db.execute("SELECT result FROM runs").fetchall() != [("ok",)]
        ):
            raise ValueError("unfinished recording")
        for (audio,) in db.execute("SELECT mp3 FROM calls WHERE mp3 IS NOT NULL"):
            if not (folder / "audio" / Path(audio).name).stat().st_size:
                raise ValueError("empty call")
    for p in files(folder):
        if p.is_symlink():
            raise ValueError("unexpected result link")
        with p.open("rb") as f:
            os.fsync(f.fileno())
        sync_folder(p.parent)
    progress.write(folder / "manifest.json", manifest(folder))
    sync_folder(folder)
    sync_folder(folder.parent)


def verify(folder, digest):
    """A good manifest alone cannot prove the bytes it references."""
    path = folder / "manifest.json"
    if sha(path) != digest or manifest(folder) != json.loads(path.read_bytes()):
        raise ValueError("result digest mismatch")


def publish(folder, target, floor):
    """Copy only sealed files. A crash can leave a hidden directory, never a partial winner."""
    digest = sha(folder / "manifest.json")
    root = target.parent
    if not root.parent.parent.is_dir():
        raise OSError("result mount unavailable")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    sync_folder(root.parent.parent)
    sync_folder(root.parent)
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=root, prefix=".incoming-") as tmp:
            incoming = Path(tmp) / "data"
            incoming.mkdir(mode=0o700)
            for p in (*files(folder), folder / "manifest.json"):
                dest = incoming / p.relative_to(folder)
                dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with p.open("rb") as src, dest.open("xb") as out:
                    while chunk := src.read(4 << 20):
                        if shutil.disk_usage(root).free < floor + len(chunk):
                            raise OSError("result floor reached")
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                sync_folder(dest.parent)
            verify(incoming, digest)
            sync_folder(incoming)
            incoming.rename(target)
    else:
        verify(target, digest)
    sync_folder(root)
    return digest


def audit_hash(folder):
    """Compare independent single-recording results, ignoring run clocks and output roots."""
    digest = hashlib.sha256()
    with immutable(folder / "harvest.db") as db:
        for table in (
            "indexed_input",
            "recordings",
            "recording_identity",
            "work",
            "result",
            "intervals",
            "metadata_only",
            "interval_work",
            "messages",
            "calls",
            "positions",
            "observations",
            "packet_checks",
            "amateur_rejections",
            "decoder_passes",
            "conversations",
            "conversation_members",
        ):
            columns = [r[1] for r in db.execute(f"pragma table_info({table})") if r[1] != "run"]
            items = ",".join("substr(mp3,-68)" if c == "mp3" else c for c in columns)
            digest.update(table.encode())
            for row in db.execute(f"SELECT {items} FROM {table}"):
                digest.update(repr(row).encode())
    for p in files(folder):
        if p.parent.name == "audio":
            digest.update(p.name.encode())
            digest.update(sha(p).encode())
    return digest.hexdigest()
