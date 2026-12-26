"""Install a paused queue and publish whole recording generations, never individual events."""

import hashlib
import json
from itertools import batched
from pathlib import Path

from airsweeper import listen_search
from airsweeper.sigmf import RecordingError

from . import bundles, leases, move_schema, overlay, replica, store

# Limit the number of recordings locked while refreshing the derived views.
PUBLISH_BATCH = 128


def _owner(previous, ordinal):
    return hashlib.sha256(f"recording:{previous}:{ordinal}".encode()).hexdigest()


def guard(pg, plan, action):
    """Ordinary loaders cannot interpret a multi-source recording."""
    if not pg.execute("SELECT to_regclass('radio.harvest_move')").fetchone()[0]:
        return
    row = pg.execute(
        """SELECT plan,phase FROM radio.harvest_move
        WHERE plan=%s OR (previous=%s AND phase<>'reverted')""",
        (plan, plan),
    ).fetchone()
    if not row or action in {
        "status",
        "pause",
        "stop",
        "drain",
        "hold-load",
        "allow-load",
        "release",
    }:
        return
    if row == (plan, "staged") and action in {"retry", "run", "resume"}:
        return
    if action == "conversations":
        return
    raise leases.PlanError("use the release move command for this queue")


def work_entries(pg, plan, entries):
    guard(pg, plan, "run")
    if not pg.execute("SELECT to_regclass('radio.harvest_selection')").fetchone()[0]:
        return entries
    selected = list(entries)
    for ordinal, decision in pg.execute(
        "SELECT ordinal,decision FROM radio.harvest_selection WHERE plan=%s", (plan,)
    ):
        entry = entries[ordinal - 1]
        readers = decision["readers"]
        channels = [
            c
            for c in entry["channels"]
            if readers.get(c.split(":")[2], {}).get("action") == "rerun"
        ]
        selected[ordinal - 1] = {**entry, "channels": channels}
    return selected


def stage(pg, cfg, entries, report, evidence, expand):
    plan, previous = report["plan"], report["previous"]
    if not expand and any(r["dependencies"] for r in report["recordings"]):
        raise leases.PlanError("overlapping readers require --expand")
    guard(pg, previous, "stage")
    if leases.mode_of(pg, previous, "") == "resume":
        raise leases.PlanError("drain the previous queue first")
    rows = pg.execute(
        """SELECT ordinal,state,digest,artifact,legacy_id,loaded IS NOT NULL FROM radio.harvest_job
        WHERE plan=%s ORDER BY ordinal FOR UPDATE""",
        (previous,),
    ).fetchall()
    published = {}
    if pg.execute("SELECT to_regclass('radio.harvest_source')").fetchone()[0]:
        published = dict(pg.execute("SELECT source,digest FROM radio.harvest_source"))
    completed = {}
    selections = []
    for (i, state, digest, artifact, legacy, loaded), decision in zip(
        rows, report["recordings"], strict=True
    ):
        if state in {"running", "kept"}:
            raise leases.PlanError("finish open leases and reservations first")
        # Reject clears the queue's loaded mark, not the last visible replica source.
        if published.get(_owner(previous, i)) != (digest if loaded else None):
            raise leases.PlanError(
                f"finish and load the previous queue replacement at ordinal {i}, then drain and stage again"
            )
        if not any(d["action"] == "rerun" for d in decision["readers"].values()):
            if digest is None:
                raise leases.PlanError(f"unfinished recording unavailable at ordinal {i}")
            completed[i] = digest, legacy
        selections.append((plan, i, digest, artifact, legacy, loaded, json.dumps(decision)))
    pg.execute(move_schema.SCHEMA, prepare=False)
    leases.seed(pg, plan, entries, completed, nodes=cfg.get("nodes", {cfg["node"]: cfg}))
    pg.execute(
        "INSERT INTO radio.harvest_move(plan,previous,evidence) VALUES(%s,%s,%s)",
        (plan, previous, json.dumps(evidence)),
    )
    with pg.cursor() as cur:
        cur.executemany(
            "INSERT INTO radio.harvest_selection VALUES(%s,%s,%s,%s,%s,%s,%s)", selections
        )


def _layer(plan, artifact, legacy, digest, readers):
    return {
        "plan": plan,
        "artifact": artifact,
        "legacy": legacy,
        "digest": digest,
        "readers": sorted(readers),
    }


def _publish(pg, cfg, plan, previous, i, legacy, revert, snapshots):
    with pg.transaction():
        pg.execute("SELECT pg_advisory_xact_lock(119323301)")
        row = pg.execute(
            f"""SELECT s.prior_digest,s.prior_artifact,s.prior_legacy,s.prior_loaded,s.decision,
                j.state,j.artifact,j.digest,j.loaded IS NOT NULL,({replica.TRUST}),
                p.digest,p.artifact,p.legacy_id,p.node
            FROM radio.harvest_selection s JOIN radio.harvest_job j USING(plan,ordinal)
            JOIN radio.harvest_job p ON p.plan=%s AND p.ordinal=s.ordinal
            WHERE s.plan=%s AND s.ordinal=%s FOR UPDATE OF j,p""",
            (previous, plan, i),
        ).fetchone()
        (
            digest,
            artifact,
            rid,
            was_loaded,
            decision,
            state,
            attempt,
            fresh,
            loaded,
            trusted,
            *prior,
        ) = row
        if prior[:3] != [digest, artifact, rid]:
            raise leases.PlanError(f"source changed at ordinal {i}")
        if loaded != revert:
            return False
        if not revert and (state != "done" or not trusted):
            raise leases.PlanError(f"incomplete or held result at ordinal {i}")
        if (
            digest
            and pg.execute(
                "SELECT 1 FROM radio.harvest_control WHERE plan=%s AND node=%s AND hold_load",
                (previous, prior[3]),
            ).fetchone()
        ):
            raise leases.PlanError(f"source held at ordinal {i}")
        readers = decision["readers"]
        changed = {
            name for name, info in readers.items() if not revert and info["action"] == "rerun"
        }
        layers = []
        if digest and readers.keys() - changed:
            layers.append(_layer(previous, artifact, rid, digest, readers.keys() - changed))
        if changed:
            layers.append(_layer(plan, attempt, None, fresh, changed))
        owner = _owner(previous, i)
        if not revert:
            source = pg.execute(
                "SELECT digest FROM harvest_source WHERE source=%s", (owner,)
            ).fetchone()
            if source != ((digest,) if was_loaded else None):
                raise leases.PlanError(f"unexpected replica source at ordinal {i}")
        if revert and not was_loaded:
            pg.execute(
                "DELETE FROM recording WHERE id=(SELECT recording_id FROM harvest_source WHERE source=%s)",
                (owner,),
            )
            pg.execute("DELETE FROM import_run WHERE source=%s", (owner,))
        else:
            spool = Path(cfg["spool"])
            spool.mkdir(mode=0o700, parents=True, exist_ok=True)
            with overlay.sources(
                Path(cfg["results"]),
                i,
                layers,
                legacy,
                spool=spool,
                floor=cfg["floor_bytes"],
                snapshots=snapshots,
            ) as inputs:
                if changed:
                    with bundles.immutable(inputs[-1][0]) as db:
                        [(stamp,)] = db.execute("SELECT stamp FROM indexed_input")
                        if decision["input_digest"] != hashlib.sha256(stamp.encode()).hexdigest():
                            raise leases.PlanError(f"input changed at ordinal {i}")
                        expected = {tuple(r) for r in decision["requests"] if r[2] in changed}
                        actual = set(
                            db.execute("SELECT hz,width,decoder FROM work WHERE state='done'")
                        )
                        if expected != actual:
                            raise leases.PlanError(f"incomplete reader set at ordinal {i}")
                listen_search.sync(
                    pg,
                    inputs[0][0],
                    owner=owner,
                    digest=overlay.fingerprint(layers),
                    part="events",
                    layers=inputs,
                )
        pg.execute("DELETE FROM radio.harvest_winner WHERE plan=%s AND ordinal=%s", (plan, i))
        with pg.cursor() as cur:
            cur.executemany(
                "INSERT INTO radio.harvest_winner VALUES(%s,%s,%s,%s,%s,%s,%s)",
                [
                    (
                        plan,
                        i,
                        name,
                        layer["plan"],
                        layer["artifact"],
                        layer["legacy"],
                        layer["digest"],
                    )
                    for layer in layers
                    for name in layer["readers"]
                ],
            )
        pg.execute(
            "UPDATE radio.harvest_job SET loaded=CASE WHEN %s THEN NULL ELSE clock_timestamp() END WHERE plan=%s AND ordinal=%s",
            (revert, plan, i),
        )
        return not was_loaded or attempt is not None


def _lost(pg, plan, ordinal, entry):
    """An input can disappear between the inventory check and a worker opening it."""
    path = Path(entry["metadata"])
    try:
        meta = store.read_meta(path, sequential=True)
        if (path.parent / meta.file).exists():
            return False
    except RecordingError:
        reason = "unusable original after staging"
    else:
        reason = "missing original after staging"
    digest, legacy, decision = pg.execute(
        """SELECT prior_digest,prior_legacy,decision FROM radio.harvest_selection
        WHERE plan=%s AND ordinal=%s""",
        (plan, ordinal),
    ).fetchone()
    if not digest:
        return False
    for item in decision["readers"].values():
        item.update(action="unavailable", reason=reason)
    pg.execute(
        "UPDATE radio.harvest_selection SET decision=%s WHERE plan=%s AND ordinal=%s",
        (json.dumps(decision), plan, ordinal),
    )
    pg.execute(
        """UPDATE radio.harvest_job SET state='done',digest=%s,legacy_id=%s,node=NULL,error=NULL
        WHERE plan=%s AND ordinal=%s""",
        (digest, legacy, plan, ordinal),
    )
    return True


def switch(pg, cfg, plan, entries, legacy, *, revert):
    """Serialise operators on their dedicated connection. Resume at the first uncommitted recording."""
    if not pg.execute("SELECT pg_try_advisory_lock(119323302)").fetchone()[0]:
        raise leases.PlanError("another release move is active")
    replica.initialise(pg)
    with pg.transaction():
        row = pg.execute(
            "SELECT previous,phase FROM radio.harvest_move WHERE plan=%s FOR UPDATE", (plan,)
        ).fetchone()
        if not row:
            raise leases.PlanError("unknown move")
        previous, phase = row
        if phase == "reverted" or (phase == "accepted" and not revert):
            return
        if phase == "reverting" and not revert:
            raise leases.PlanError("finish reverting first")
        leases.control(pg, plan, "", "drain")
        jobs = pg.execute(
            "SELECT ordinal,state FROM radio.harvest_job WHERE plan=%s ORDER BY ordinal", (plan,)
        ).fetchall()
        if any(
            state == "running"
            or (not revert and state != "done" and not _lost(pg, plan, i, entries[i - 1]))
            for i, state in jobs
        ):
            raise leases.PlanError("finish the new queue first")
        pg.execute(
            "UPDATE radio.harvest_move SET phase=%s WHERE plan=%s",
            ("reverting" if revert else "accepting", plan),
        )
    snapshots = {}
    target = previous if revert else plan
    for batch in batched(jobs, PUBLISH_BATCH, strict=False):
        with pg.transaction():
            changed = False
            for ordinal, _ in batch:
                if _publish(pg, cfg, plan, previous, ordinal, legacy, revert, snapshots):
                    changed = True
            last = batch[-1] == jobs[-1]
            # Replacing events cascades to conversation_members. Never expose the gap,
            # including if the next batch fails or the operator goes straight to revert.
            if last:
                final = (
                    not revert
                    or pg.execute(
                        "SELECT bool_and(loaded IS NOT NULL) FROM radio.harvest_job WHERE plan=%s",
                        (target,),
                    ).fetchone()[0]
                )
                if not final:
                    pg.execute("DELETE FROM activity_hour")
                replica.refresh(pg, target, final=final)
                pg.execute(
                    "UPDATE radio.harvest_move SET phase=%s WHERE plan=%s",
                    ("reverted" if revert else "accepted", plan),
                )
            elif changed:
                replica.refresh(pg, target, rollup=True)


def index(pg, plan):
    """Export a complete, ordered set. Never infer missing reader ownership from events."""
    row = pg.execute(
        "SELECT previous,phase FROM radio.harvest_move WHERE plan=%s", (plan,)
    ).fetchone()
    if not row or row[1] not in {"accepted", "reverted"}:
        raise leases.PlanError("finish accepting or reverting before export")
    previous, phase = row
    jobs = []
    for i, legacy, digest, artifact, decision in pg.execute(
        "SELECT ordinal,prior_legacy,prior_digest,prior_artifact,decision FROM radio.harvest_selection WHERE plan=%s ORDER BY ordinal",
        (plan,),
    ).fetchall():
        if phase == "reverted":
            if not digest:
                continue
            layers = [_layer(previous, artifact, legacy, digest, decision["readers"])]
        else:
            layers = [
                _layer(*values)
                for values in pg.execute(
                    """SELECT source_plan,artifact,legacy_id,digest,array_agg(reader) FROM radio.harvest_winner
                WHERE plan=%s AND ordinal=%s GROUP BY source_plan,artifact,legacy_id,digest ORDER BY source_plan=%s""",
                    (plan, i, plan),
                )
            ]
            if {name for layer in layers for name in layer["readers"]} != decision[
                "readers"
            ].keys():
                raise leases.PlanError("incomplete recording index")
        jobs.append({"ordinal": i, "legacy": legacy, "layers": layers})
    return {"plan": plan, "phase": phase, "recordings": jobs}
