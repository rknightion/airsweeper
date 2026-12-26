"""Release moves on the disposable PostgreSQL fixture only."""

import json
from pathlib import Path

from airsweeper import harvest
from airsweeper.harvest import bundles, cluster, leases, move, move_schema, recording
from tests.test_harvest_cluster import example

pytest_plugins = ["tests.test_listen_search"]


def half_finished(pg, dsn, tmp_path):
    entries = [example(tmp_path, n) for n in (3, 4)]
    for entry in entries:
        entry.update(
            channels=["200000000:15000:listen-am", "200015000:6000:observe"], cost=4, fetch_bytes=20
        )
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
