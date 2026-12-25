"""Load one immutable result at a time into the optional search replica."""

import hashlib
from pathlib import Path

from airsweeper import listen_search

from . import bundles


def consume(pg, cfg, plan, legacy, load, ordinal=None):
    """The load mark and the existing search importer share one outer transaction."""
    if load:
        listen_search.initialise(pg)
    snapshot = None
    checked = 0
    results = pg.execute(
        """SELECT ordinal,digest,artifact,legacy_id,loaded FROM radio.harvest_job
         WHERE plan=%s AND state='done' AND (%s::int IS NULL OR ordinal=%s)
         AND (NOT %s OR loaded IS NULL) ORDER BY ordinal""",
        (plan, ordinal, ordinal, load),
    ).fetchall()
    if ordinal and not results and not load:
        raise ValueError("no completed result")
    for i, digest, artifact, rid, _ in results:
        if rid is not None:
            if not legacy:
                raise ValueError("provide the frozen legacy store")
            source = legacy.absolute()
            if snapshot is None:
                snapshot = bundles.sha(source)
            if digest != snapshot:
                raise ValueError("legacy store changed")
        else:
            folder = Path(cfg["results"]) / plan / str(i) / str(artifact)
            bundles.verify(folder, digest)
            source = folder / "harvest.db"
        if load:
            with pg.transaction():
                if not pg.execute(
                    """SELECT 1 FROM radio.harvest_job WHERE plan=%s AND ordinal=%s
                  AND digest=%s AND loaded IS NULL FOR UPDATE""",
                    (plan, i, digest),
                ).fetchone():
                    continue
                key = hashlib.sha256(f"recording:{plan}:{i}".encode()).hexdigest()
                listen_search.sync(pg, source, recording=rid, owner=key)
                pg.execute(
                    "UPDATE radio.harvest_job SET loaded=clock_timestamp() WHERE plan=%s AND ordinal=%s",
                    (plan, i),
                )
        checked += 1
    print("loaded" if load else "verified", checked)
