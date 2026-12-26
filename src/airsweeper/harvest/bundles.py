"""Seal a recording on local disk before publishing to a shared result folder."""

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from itertools import zip_longest
from pathlib import Path

from airsweeper.sigmf import sync_folder

from . import parse, progress, store
from .leases import PlanError


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def immutable(path, *, journal_error=PlanError):
    """Read only a closed, checkpointed file, without creating shared memory on a mount."""
    if (
        path.with_name(path.name + "-wal").exists()
        and path.with_name(path.name + "-wal").stat().st_size
    ) or path.with_name(path.name + "-journal").exists():
        raise journal_error("database has a journal")
    return closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True))


def carry_over(path: Path, entries):
    """Keep completed work in a frozen store. Reject ambiguous matches and partial successes."""
    result = {}
    digest = sha(path)
    with immutable(path) as db:
        if db.execute("pragma quick_check").fetchall() != [("ok",)]:
            raise PlanError("damaged prior store")
        if db.execute("pragma foreign_key_check").fetchone():
            raise PlanError("inconsistent prior store")
        by_path = {}
        unfinished = set()
        for source, hz, width, name, state in db.execute(
            "SELECT path,hz,width,decoder,state FROM work"
        ):
            by_path.setdefault(source, set()).add((source, hz, width, name))
            if state != "done":
                unfinished.add(source)
        ids = {}
        for rid, location in db.execute("SELECT recording,location FROM recording_identity"):
            if location in ids:
                raise PlanError(f"ambiguous prior recording IDs {ids[location]}, {rid}")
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
                    raise PlanError(f"partial or changed work at ordinal {ordinal}")
                if str(source) in unfinished:
                    continue
                rid = ids.get(str(source.parent / meta.file))
                if rid is None:
                    raise PlanError(f"unmatched completed recording at ordinal {ordinal}")
                result[ordinal] = (digest, rid)
        if by_path:
            raise PlanError("completed recording outside plan")
    return result


def files(folder):
    yield folder / "harvest.db"
    for name in ("audio", "marks", "checks"):
        yield from sorted(p for p in (folder / name).rglob("*") if p.is_file())


def manifest(folder):
    return {str(p.relative_to(folder)): sha(p) for p in files(folder)}


def arithmetic():
    return {
        k: os.environ.get(k)
        for k in (
            "OPENBLAS_NUM_THREADS",
            "MKL_NUM_THREADS",
            "OMP_NUM_THREADS",
            "NUMEXPR_NUM_THREADS",
            "OPENBLAS_CORETYPE",
            "NPY_DISABLE_CPU_FEATURES",
            "MKL_CBWR",
            "BLIS_NUM_THREADS",
            "OMP_THREAD_LIMIT",
            "OMP_DYNAMIC",
            "GLIBC_TUNABLES",
            "VOLK_GENERIC",
            "VECLIB_MAXIMUM_THREADS",
        )
    }


def seal(folder):
    """Validate SQLite, referenced media and hashes before exposing a completion marker."""
    # Sealing is part of the worker; keep its existing error class tokens.
    with immutable(folder / "harvest.db", journal_error=ValueError) as db:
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
    progress.write(
        folder / "manifest.json", {"files": manifest(folder), "arithmetic": arithmetic()}
    )
    sync_folder(folder)
    sync_folder(folder.parent)


def verify(folder, digest, *, digest_error=PlanError):
    """A good manifest alone cannot prove the bytes it references."""
    path = folder / "manifest.json"
    if sha(path) != digest or manifest(folder) != json.loads(path.read_bytes())["files"]:
        raise digest_error("result digest mismatch")


@contextmanager
def private_copy(folder, digest, spool, floor=0):
    """The shared mount may map UID numbers. Authenticate the exact local bytes opened."""
    data = (folder / "manifest.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise PlanError("manifest changed")
    files = json.loads(data)["files"]
    with tempfile.TemporaryDirectory(dir=spool) as tmp:
        if shutil.disk_usage(tmp).free < floor + (folder / "harvest.db").stat().st_size:
            raise OSError("loader disk floor")
        target = Path(tmp) / "harvest.db"
        with (folder / "harvest.db").open("rb") as src, target.open("xb") as dst:
            os.fchmod(dst.fileno(), 0o600)
            shutil.copyfileobj(src, dst, 4 << 20)
        if sha(target) != files["harvest.db"]:
            raise PlanError("database changed")
        for name, expected in files.items():
            if name != "harvest.db" and sha(folder / name) != expected:
                raise PlanError("attachment changed")
        yield target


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
            incoming.chmod(0o700)
            for p in (*files(folder), folder / "manifest.json"):
                dest = incoming / p.relative_to(folder)
                dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                dest.parent.chmod(0o700)
                with p.open("rb") as src, dest.open("xb") as out:
                    os.fchmod(out.fileno(), 0o600)
                    while chunk := src.read(4 << 20):
                        if shutil.disk_usage(root).free < floor + len(chunk):
                            raise OSError("result floor reached")
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                sync_folder(dest.parent)
            verify(incoming, digest, digest_error=ValueError)
            sync_folder(incoming)
            incoming.rename(target)
    else:
        verify(target, digest, digest_error=ValueError)
    sync_folder(root)
    return digest


def quarantine(root, folder, target, floor):
    """An unaccepted attempt can never be reused. Preserve its checked copy on the share."""
    digest = sha(folder / "manifest.json")
    hold = target.parent / "holding" / target.name
    if not hold.exists() and target.exists():
        verify(target, digest)
        hold.parent.mkdir(mode=0o700, exist_ok=True)
        target.rename(hold)
        sync_folder(target.parent)
        sync_folder(hold.parent)
    elif not hold.exists():
        publish(folder, hold, floor)
    verify(hold, digest)
    shutil.rmtree(root)


def audit_hash(folder, *, snapshot=None, recording=1, source=None):
    """Compare rows in storage order. Resolve local IDs and hash the referenced MP3 bytes."""
    digest = hashlib.sha256()
    for _, payload, _ in _audit_rows(folder, snapshot, recording, source):
        digest.update(payload)
    return digest.hexdigest()


def difference(expected, actual):
    """Describe the first differing audit item without exposing either row."""
    previous = "indexed_input"
    with closing(_audit_rows(expected)) as left, closing(_audit_rows(actual)) as right:
        for a, b in zip_longest(left, right):
            if a is None or b is None or a[0] != b[0]:
                # Table boundaries are emitted even for empty tables.
                table = (a or b)[0] if a is None or b is None else previous
                return f"{table} count"
            previous = a[0]
            if a[1] != b[1]:
                kind = "audio" if a[2] != b[2] else "row"
                return f"{previous} {kind}"
    return "index digest"


def _audit_rows(folder, snapshot=None, recording=1, source=None):
    with immutable(snapshot or folder / "harvest.db") as db:
        if source is None:
            [(source,)] = db.execute("SELECT path FROM indexed_input")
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
            "observations",
            "packet_checks",
            "amateur_rejections",
            "decoder_passes",
        ):
            columns = [r[1] for r in db.execute(f"pragma table_info({table})")]
            by_path = "path" in columns and table != "recordings"
            field = "path" if by_path else "id" if table == "recordings" else "recording"
            visible = [
                c
                for c in columns
                if c not in ("run", "id", "recording") and not (table == "work" and c == "attempts")
            ]
            order = " ORDER BY id" if "id" in columns else ""
            yield table, table.encode(), None
            for row in db.execute(
                f"SELECT {','.join(visible)} FROM {table} WHERE {field}=?{order}",
                (str(source) if by_path else recording,),
            ):
                if table == "indexed_input":
                    row = (row[0], json.loads(row[1])[:3])
                if table == "work":
                    row = tuple(
                        {k: v for k, v in json.loads(v).items() if k not in ("mtime", "metadata")}
                        if c == "settings"
                        else v
                        for c, v in zip(visible, row, strict=True)
                    )
                media = None
                if table == "calls" and (audio := row[visible.index("mp3")]):
                    path = Path(str(audio))
                    if not snapshot:
                        path = folder / "audio" / path.name
                    media = sha(path)
                    row = tuple(
                        (path.name, media) if c == "mp3" else v
                        for c, v in zip(visible, row, strict=True)
                    )
                yield table, repr(row).encode(), media
        for row in db.execute(
            """SELECT m.event_key,p.call,p.latitude,p.longitude,p.altitude,p.speed,p.course,p.format
             FROM messages m JOIN positions p ON p.message=m.id WHERE m.recording=? ORDER BY m.id""",
            (recording,),
        ):
            yield "positions", repr(row).encode(), None
