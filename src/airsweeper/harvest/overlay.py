"""One recording's immutable reader sources, shared by search and browser import."""

import hashlib
import json
import re
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import bundles


def fingerprint(layers):
    if len(layers) == 1:
        return layers[0]["digest"]
    return hashlib.sha256(json.dumps(layers, sort_keys=True).encode()).hexdigest()


@contextmanager
def sources(root, ordinal, layers, legacy=None, *, spool=None, floor=0, snapshots=None):
    """Authenticate both sides before opening either as the effective result."""
    if type(ordinal) is not int or ordinal < 1 or not 1 <= len(layers) <= 2:
        raise ValueError("invalid recording index")
    result = []
    readers = set()
    with ExitStack() as stack:
        for layer in layers:
            plan, attempt, rid, digest, names = (
                layer[k] for k in ("plan", "artifact", "legacy", "digest", "readers")
            )
            if not re.fullmatch("[a-f0-9]{64}", plan) or not names or readers.intersection(names):
                raise ValueError("ambiguous reader source")
            readers.update(names)
            if rid is not None:
                if snapshots is None:
                    snapshots = {}
                if legacy and legacy not in snapshots:
                    snapshots[legacy] = bundles.sha(legacy)
                if (
                    result
                    or attempt is not None
                    or type(rid) is not int
                    or rid <= 0
                    or not legacy
                    or snapshots[legacy] != digest
                ):
                    raise ValueError("wrong legacy snapshot")
                path = legacy.absolute()
                folder = path.parent
            else:
                if type(attempt) is not int or attempt <= 0:
                    raise ValueError("missing winning attempt")
                folder = root / plan / str(ordinal) / str(attempt)
                if folder.resolve(strict=True) != folder:
                    raise ValueError("unexpected result link")
                if spool is None:
                    bundles.verify(folder, digest)
                    path = folder / "harvest.db"
                else:
                    path = stack.enter_context(bundles.private_copy(folder, digest, spool, floor))
                with bundles.immutable(path) as db:
                    [(rid,)] = db.execute("SELECT id FROM recordings")
            result.append((path, rid, names, folder))
        yield result


def project(db, sources):
    """Union selected events only, remapping the second database's local integer keys."""
    rid = int(sources[0][1])
    for table, column in (("recordings", "id"), ("observations", "recording")):
        db.execute(f"CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} WHERE {column}={rid}")
    pieces = {table: [] for table in ("calls", "messages", "positions", "runs")}
    for index, (path, recording, readers, folder) in enumerate(sources):
        schema = "extra" if index else "main"
        if index:
            db.execute("ATTACH DATABASE ? AS extra", (path.as_uri() + "?immutable=1",))
            if (
                db.execute("SELECT uid FROM extra.recording_identity").fetchone()
                != db.execute(
                    "SELECT uid FROM main.recording_identity WHERE recording=?", (rid,)
                ).fetchone()
            ):
                raise ValueError("recording identity changed")
        db.create_function(f"selected{index}", 1, set(readers).__contains__)

        def audio(name, directory=folder):
            return str(directory / "audio" / Path(name).name) if name else None

        db.create_function(f"audio{index}", 1, audio)
        for table, queries in pieces.items():
            columns = [r[1] for r in db.execute(f"PRAGMA {schema}.table_xinfo({table})")]
            values = []
            for col in columns:
                expr = col
                if col == "recording":
                    expr = str(rid)
                elif col == "mp3":
                    expr = f"CASE WHEN encrypted=1 THEN NULL ELSE audio{index}(mp3) END"
                elif index and col in {"id", "run", "message", "call"}:
                    expr = "-" + col
                values.append(f'({expr}) AS "{col}"')
            query = f"SELECT {','.join(values)} FROM {schema}.{table}"
            if table in ("calls", "messages"):
                query += f" WHERE recording={int(recording)}"
                if len(sources) > 1:
                    query += f" AND selected{index}(decoder)"
            queries.append(query)
    for table, queries in pieces.items():
        db.execute(f"CREATE TEMP VIEW {table} AS " + " UNION ALL ".join(queries))
