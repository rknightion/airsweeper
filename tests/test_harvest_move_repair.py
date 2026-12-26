"""Guard the evidence boundary and the published views on failed release moves."""

import json
from pathlib import Path

import pytest

from airsweeper import harvest, listen_feed, listen_shared, listen_store
from airsweeper.harvest import bundles, changeover, cluster, leases, move
from tests.test_harvest_move_pg import half_finished, run_queue

pytest_plugins = ["tests.test_listen_search"]


@pytest.mark.parametrize(
    ("reader", "program"),
    [
        ("packet-tyre-rtl433", "rtl_433"),
        ("packet-toyota-tpms", "rtl_433"),
        ("packet-eurochron", "rtl_433"),
        ("packet-x3d", "rtl_433"),
        ("packet-rs41", "rs41mod"),
        ("packet-flex", "multimon-ng"),
        ("packet-lrpt", "satdump"),
        ("listen-ft8", "jt9"),
        ("listen-nfm", "ffmpeg"),
    ],
)
def test_missing_tool_evidence(reader, program):
    tools = {"runtime": {"python": "synthetic"}, "readers": {reader: {}, "observe": {}}}
    old = move.inventory("old", Path(harvest.__file__).parents[1], tools)
    new = {**old, "release": "new"}
    assert f"missing {program} version" in move.differences(old, new, reader)
    assert move.differences(old, new, "observe") == []
    tools["readers"][reader][program] = "one"
    assert move.differences(old, new, reader) == []


def published(pg, dsn, tmp_path):
    args, old, _ = half_finished(pg, dsn, tmp_path)
    settings = json.loads(Path(args[0]).read_bytes())
    prior = tmp_path / "prior"
    prior.write_text(json.dumps({**settings, "release": "old"}))
    for action in ("load", "conversations"):
        cluster.command([str(prior), action])
    [(key,)] = pg.execute("SELECT event_key FROM radio.event")
    return args, old, settings, prior, key


def test_rejected_source_refuses_stage(postgres, tmp_path):
    pg, dsn = postgres
    args, old, _, prior, key = published(pg, dsn, tmp_path)
    cluster.command([str(prior), "reject", "--ordinal", "1"])
    assert leases.counts(pg, old) == {"ready": 2, "loaded": 0}
    assert pg.execute("SELECT event_key FROM radio.event").fetchall() == [(key,)]
    with pytest.raises(leases.PlanError, match=r"finish and load.*ordinal 1"):
        move.command(["stage", *args])
    assert pg.execute("SELECT DISTINCT plan FROM radio.harvest_job").fetchall() == [(old,)]
    assert pg.execute("SELECT to_regclass('radio.harvest_move')").fetchone() == (None,)
    assert pg.execute("SELECT event_key FROM radio.event").fetchall() == [(key,)]


def test_later_failure_and_direct_revert(postgres, tmp_path, monkeypatch):
    # Force a commit boundary between the two generated recordings.
    monkeypatch.setattr(changeover, "PUBLISH_BATCH", 1, raising=False)
    monkeypatch.setattr(listen_feed, "_quiet", lambda name, root: False)
    pg, dsn = postgres
    args, old, settings, _, key = published(pg, dsn, tmp_path)
    root = Path(settings["results"])
    plan, _ = leases.read_plan(Path(settings["plan"]), "new")
    legacy = root / "legacy"
    (legacy / "audio").mkdir(parents=True, mode=0o700)
    legacy.chmod(0o700)
    with listen_store.run(legacy / "harvest.db", {}):
        pass
    page = tmp_path / "page.db"
    listen_feed.publish(legacy / "harvest.db", page, legacy)
    index = tmp_path / "accepted.csv"
    digest = bundles.sha(root / old / "1/1/manifest.json")
    index.write_text(f"{old},1,1,,{digest}\n")
    listen_shared.publish(index, page, root, legacy)
    snapshot = bundles.sha(page)

    def check_views():
        assert bundles.sha(page) == snapshot
        with bundles.immutable(page) as db:
            assert db.execute(
                "SELECT event_key FROM calls JOIN conversation_members ON calls.id=conversation_members.call"
            ).fetchall() == [(key,)]
        assert pg.execute("SELECT event_key FROM radio.event").fetchall() == [(key,)]
        assert pg.execute(
            "SELECT event_key FROM radio.event JOIN radio.conversation_parts ON event.id=conversation_parts.call"
        ).fetchall() == [(key,)]

    check_views()
    move.command(["stage", *args, "--rerun", "observe"])
    run_queue(args)
    (root / plan / "2/1/manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="manifest"):
        move.command(["accept", args[0]])
    assert leases.counts(pg, plan) == {"done": 2, "loaded": 1}
    assert pg.execute(
        "SELECT source_plan FROM radio.harvest_winner WHERE ordinal=1 AND reader='observe'"
    ).fetchone() == (plan,)
    check_views()
    move.command(["revert", args[0]])
    assert leases.counts(pg, plan) == {"done": 2, "loaded": 0}
    assert pg.execute("SELECT DISTINCT source_plan FROM radio.harvest_winner").fetchall() == [
        (old,)
    ]
    check_views()
