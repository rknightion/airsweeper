"""Release moves on the disposable PostgreSQL fixture only."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from airsweeper import harvest, listen_feed, listen_shared, listen_store
from airsweeper.harvest import bundles, cluster, decode, leases, move, move_schema, recording
from tests.test_harvest_cluster import example

pytest_plugins = ["tests.test_listen_search"]


def half_finished(pg, dsn, tmp_path, *, frozen=False, overlap=False):
    entries = [example(tmp_path, n) for n in (3, 4)]
    for entry in entries:
        entry.update(
            channels=["200000000:15000:listen-am", "200015000:6000:observe"], cost=4, fetch_bytes=20
        )
    if overlap:
        entries[0]["channels"][1] = "200000000:15000:observe"
    plan = tmp_path / "plan"
    plan.write_text("".join(json.dumps(row) + "\n" for row in entries))
    settings = tmp_path / "settings"
    results = tmp_path / "results"
    cfg = {
        "node": "test",
        "plan": str(plan),
        "release": "new",
        "dsn_file": str(dsn),
        "spool": str(tmp_path / "spool"),
        "results": str(results),
        "workers": 1,
        "threads": 2,
        "budget_mib": 1024,
        "copy_slots": 1,
        "floor_bytes": 0,
        "result_floor_bytes": 0,
        "lease_seconds": 10,
    }
    settings.write_text(json.dumps(cfg))
    old, _ = leases.read_plan(plan, "old")
    if frozen:
        folder = results / "legacy"
        assert harvest.run(
            folder,
            [Path(entries[0]["metadata"])],
            entries[0]["channels"],
            1,
            0,
            False,
            False,
            retain=True,
        )
        leases.seed(pg, old, entries, bundles.carry_over(folder / "harvest.db", entries))
    else:
        leases.seed(pg, old, entries, {})
        leases.control(pg, old, "", "resume")
        lease = leases.claim(pg, old, cfg, [])
        assert lease is not None and lease.ordinal == 1
        folder = results / old / "1" / str(lease.attempt)
        folder.parent.mkdir(parents=True)
        recording.record({"release": "old"}, entries[0], folder, folder)
        digest = bundles.sha(folder / "manifest.json")
        leases.finish(pg, old, "test", 1, lease.attempt, digest=digest)
    leases.control(pg, old, "", "drain")
    versions = {
        "runtime": {"python": "synthetic"},
        "readers": {"listen-am": {"ffmpeg": "one"}, "observe": {}},
    }
    package = Path(harvest.__file__).parents[1]
    args = [str(settings)]
    for release in ("old", "new"):
        evidence = tmp_path / release
        evidence.write_text(json.dumps(move.inventory(release, package, versions)))
        args.append(str(evidence))
    return args, old, entries


def test_move_dry_run(postgres, tmp_path, capsys):
    pg, dsn = postgres
    args, old, entries = half_finished(pg, dsn, tmp_path)
    move.command(["dry-run", *args, "--rerun", "observe", "--ordinal", "1"])
    report = json.loads(capsys.readouterr().out)
    assert report["counts"] == {"rerun": 3, "adopt": 1}
    assert report["cost"] == 8 and report["fetch_bytes"] == 40
    assert report["recordings"][0]["readers"]["listen-am"]["action"] == "adopt"
    assert report["recordings"][1]["readers"]["listen-am"]["reason"] == "unfinished"
    assert pg.execute("SELECT to_regclass('radio.harvest_move')").fetchone() == (None,)
    assert leases.counts(pg, report["plan"]) == {"loaded": 0}
    assert leases.counts(pg, old) == {"done": 1, "ready": 1, "loaded": 0}
    Path(entries[0]["metadata"]).unlink()
    move.command(["dry-run", *args])
    gone = json.loads(capsys.readouterr().out)
    assert gone["counts"] == {"unavailable": 2, "rerun": 2}
    assert gone["fetch_bytes"] == 20 and gone["cost"] == 4
    for _ in range(2):
        pg.execute(move_schema.SCHEMA, prepare=False)
    assert leases.counts(pg, old) == {"done": 1, "ready": 1, "loaded": 0}
    assert cluster.settings(Path(args[0]))["release"] == "new"


def run_queue(args):
    cluster.command([args[0], "resume", "--all"])
    subprocess.run(
        [sys.executable, "-m", "airsweeper.harvest.cluster", args[0], "run"],
        check=True,
        timeout=40,
        env={
            **os.environ,
            "OTEL_SDK_DISABLED": "true",
            "PYTHONPATH": str(Path(__file__).parents[1]),
        },
    )


def test_switch_and_revert(postgres, tmp_path, capsys, monkeypatch):
    # The optional soundfile loudness probe is not part of the search extra.
    monkeypatch.setattr(listen_feed, "_quiet", lambda name, root: False)
    pg, dsn = postgres
    args, old, _ = half_finished(pg, dsn, tmp_path)
    settings = json.loads(Path(args[0]).read_bytes())
    prior = tmp_path / "prior"
    prior.write_text(json.dumps({**settings, "release": "old"}))
    cluster.command([str(prior), "load"])
    [(old_key, audio)] = pg.execute(
        "SELECT event_key,mp3 FROM radio.event JOIN radio.call ON event.id=call.event_id"
    )
    root = Path(settings["results"])
    original = root / old / "1/1"
    digest = bundles.sha(original / "manifest.json")
    move.command(["stage", *args, "--rerun", "observe"])
    plan, _ = leases.read_plan(Path(settings["plan"]), "new")
    with pytest.raises(leases.PlanError, match="finish the new queue"):
        move.command(["accept", args[0]])
    assert pg.execute("SELECT event_key FROM radio.event").fetchall() == [(old_key,)]
    run_queue(args)
    with bundles.immutable(root / plan / "1/1/harvest.db") as db:
        assert db.execute("SELECT decoder FROM work").fetchall() == [("observe",)]
    assert leases.counts(pg, old) == {"done": 1, "ready": 1, "loaded": 1}
    assert leases.counts(pg, plan) == {"done": 2, "loaded": 0}
    for _ in range(2):
        move.command(["accept", args[0]])
    assert leases.counts(pg, plan) == {"done": 2, "loaded": 2}
    assert pg.execute(
        "SELECT count(*) FROM radio.event WHERE event_key=%s", (old_key,)
    ).fetchone() == (1,)
    assert pg.execute("SELECT count(*) FROM radio.call").fetchone() == (2,)
    seed = tmp_path / "seed.db"
    legacy = root / "legacy"
    legacy.mkdir(mode=0o700)
    with listen_store.run(legacy / "harvest.db", {}):
        pass
    listen_feed.publish(legacy / "harvest.db", seed, legacy)
    page = tmp_path / "page.db"
    index = tmp_path / "index"

    def rebuild():
        capsys.readouterr()
        move.command(["index", args[0]])
        index.write_text(capsys.readouterr().out)
        listen_shared.publish(index, page, root, legacy, seed=seed)

    rebuild()
    with bundles.immutable(page) as db:
        assert db.execute("SELECT mp3 FROM calls WHERE event_key=?", (old_key,)).fetchall() == [
            (audio,)
        ]
        assert db.execute("SELECT count(*) FROM calls").fetchone() == (2,)
    saved = bundles.sha(page)
    manifest = root / plan / "2/1/manifest.json"
    raw = manifest.read_bytes()
    manifest.write_text("{}")
    with pytest.raises(ValueError, match="digest"):
        rebuild()
    assert bundles.sha(page) == saved
    manifest.write_bytes(raw)
    move.command(["revert", args[0]])
    rebuild()
    with bundles.immutable(page) as db:
        assert db.execute("SELECT event_key,mp3 FROM calls").fetchall() == [(old_key, audio)]
    assert pg.execute("SELECT event_key FROM radio.event").fetchall() == [(old_key,)]
    bundles.verify(original, digest)
    assert not pg.execute("SELECT 1 FROM radio.activity_hour").fetchone()


def empty_reader(work, token):
    """Simulate a corrected external reader returning no calls for the selected job."""
    rows, errors, seconds, checksum = decode.scan(work, token)
    if len(work.requests) == 1:
        for row in rows.values():
            row.output.clear()
    return rows, errors, seconds, checksum


def test_zero_replacement_and_failed_move(postgres, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(listen_feed, "_quiet", lambda name, root: False)
    pg, dsn = postgres
    args, old, _ = half_finished(pg, dsn, tmp_path)
    settings = json.loads(Path(args[0]).read_bytes())
    prior = tmp_path / "prior"
    prior.write_text(json.dumps({**settings, "release": "old"}))
    cluster.command([str(prior), "load"])
    [(key,)] = pg.execute("SELECT event_key FROM radio.event")
    settings["processor"] = "tests.test_harvest_move_pg:empty_reader"
    Path(args[0]).write_text(json.dumps(settings))
    move.command(["stage", *args, "--rerun", "listen-am"])
    run_queue(args)
    plan, _ = leases.read_plan(Path(settings["plan"]), "new")
    root = Path(settings["results"])
    manifest = root / plan / "1/1/manifest.json"
    raw = manifest.read_bytes()
    manifest.write_text("{}")
    with pytest.raises(ValueError, match="manifest"):
        move.command(["accept", args[0]])
    assert pg.execute("SELECT event_key FROM radio.event").fetchall() == [(key,)]
    assert not pg.execute("SELECT 1 FROM radio.harvest_winner").fetchone()
    manifest.write_bytes(raw)
    move.command(["accept", args[0]])
    assert not pg.execute("SELECT 1 FROM radio.event WHERE event_key=%s", (key,)).fetchone()
    assert pg.execute(
        "SELECT reader,source_plan FROM radio.harvest_winner WHERE ordinal=1 ORDER BY reader"
    ).fetchall() == [("listen-am", plan), ("observe", old)]
    legacy = root / "legacy"
    legacy.mkdir(mode=0o700)
    with listen_store.run(legacy / "harvest.db", {}):
        pass
    seed, page, index = (tmp_path / name for name in ("seed.db", "page.db", "index"))
    listen_feed.publish(legacy / "harvest.db", seed, legacy)
    capsys.readouterr()
    move.command(["index", args[0]])
    index.write_text(capsys.readouterr().out)
    listen_shared.publish(index, page, root, legacy, seed=seed)
    with bundles.immutable(page) as db:
        assert not db.execute("SELECT 1 FROM calls WHERE event_key=?", (key,)).fetchone()
        assert db.execute("SELECT count(*) FROM recordings").fetchone() == (2,)
    move.command(["revert", args[0]])
    assert pg.execute("SELECT event_key FROM radio.event").fetchall() == [(key,)]


def test_legacy_retention(postgres, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(listen_feed, "_quiet", lambda name, root: False)
    pg, dsn = postgres
    args, old, _ = half_finished(pg, dsn, tmp_path, frozen=True)
    root = tmp_path / "results"
    legacy = root / "legacy/harvest.db"
    seed = tmp_path / "seed.db"
    listen_feed.publish(legacy, seed, legacy.parent)
    capsys.readouterr()
    move.command(
        [
            "stage",
            *args,
            "--legacy",
            str(legacy),
            "--keep",
            "listen-am",
            "reviewed unchanged between old and new",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert report["recordings"][0]["legacy"]
    assert report["recordings"][0]["readers"]["listen-am"]["action"] == "kept, not proved"
    assert report["recordings"][0]["readers"]["observe"]["action"] == "rerun"
    run_queue(args)
    move.command(["accept", args[0], "--legacy", str(legacy)])
    assert pg.execute(
        "SELECT source_plan,legacy_id FROM radio.harvest_winner WHERE ordinal=1 AND reader='listen-am'"
    ).fetchone() == (old, 1)
    capsys.readouterr()
    move.command(["index", args[0]])
    index = tmp_path / "index"
    index.write_text(capsys.readouterr().out)
    page = tmp_path / "page.db"
    listen_shared.publish(index, page, root, legacy.parent, seed=seed)
    with bundles.immutable(seed) as db:
        [(key, audio)] = db.execute("SELECT event_key,mp3 FROM calls")
    with bundles.immutable(page) as db:
        assert db.execute("SELECT mp3 FROM calls WHERE event_key=?", (key,)).fetchall() == [
            (str(legacy.parent / "audio" / Path(audio).name),)
        ]
        assert db.execute("SELECT count(*) FROM calls").fetchone() == (2,)


def test_expansion_and_abort(postgres, tmp_path):
    pg, dsn = postgres
    args, old, _ = half_finished(pg, dsn, tmp_path, overlap=True)
    with pytest.raises(leases.PlanError, match="expand"):
        move.command(["stage", *args, "--rerun", "observe"])
    assert pg.execute("SELECT DISTINCT plan FROM radio.harvest_job").fetchall() == [(old,)]
    move.command(["stage", *args, "--rerun", "observe", "--expand"])
    with pytest.raises(leases.PlanError, match="move command"):
        cluster.command([args[0], "load"])
    move.command(["revert", args[0]])
    assert leases.counts(pg, old) == {"done": 1, "ready": 1, "loaded": 0}
    assert pg.execute("SELECT phase FROM radio.harvest_move").fetchone() == ("reverted",)


def test_missing_after_preview(postgres, tmp_path, capsys):
    pg, dsn = postgres
    args, old, entries = half_finished(pg, dsn, tmp_path)
    move.command(["dry-run", *args, "--rerun", "listen-am"])
    assert json.loads(capsys.readouterr().out)["counts"]["rerun"] == 3
    Path(entries[0]["metadata"]).unlink()
    move.command(["stage", *args, "--rerun", "listen-am"])
    assert json.loads(capsys.readouterr().out)["counts"] == {"unavailable": 2, "rerun": 2}
    run_queue(args)
    move.command(["accept", args[0]])
    assert pg.execute(
        "SELECT reader,source_plan FROM radio.harvest_winner WHERE ordinal=1 ORDER BY reader"
    ).fetchall() == [("listen-am", old), ("observe", old)]
    assert pg.execute("SELECT count(*) FROM radio.call").fetchone() == (2,)
