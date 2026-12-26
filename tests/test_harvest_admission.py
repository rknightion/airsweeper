"""Resource limits must leave synthetic work and its replay identity intact."""

import sqlite3
from contextlib import closing

import pytest

from airsweeper import harvest
from airsweeper.harvest import progress, service
from tests.helpers import record


def test_admission_tracks_active_inputs_and_releases_memory(tmp_path, monkeypatch):
    costs = {}
    for i, cost in enumerate([4, 4, 1, 1, 1, 1]):
        meta, reader = record(
            tmp_path,
            [],
            seconds=0.2,
            centre_hz=200000000,
            rate_hz=200000,
            seed=i + 1,
            name=f"source{i}",
        )
        reader.close()
        costs[(tmp_path / meta.file).with_suffix(".sigmf-meta")] = cost
    clock = tmp_path / "clock.json"
    monkeypatch.setenv("AIRSWEEPER_RUN_CLOCK", str(clock))
    progress.write(clock, {"worker_limit": 3})
    live = set()
    samples = []
    claimed, finished = harvest.store.claim, harvest.store.finish

    def claim(db, path, *args):
        work = claimed(db, path, *args)
        if work:
            live.add(path)
            samples.append((len(live), sum(costs[p] for p in live)))
            if len(samples) == 4:
                # Simulate thawing with fewer slots while three files are active.
                progress.write(clock, {"worker_limit": 1})
        return work

    def finish(db, ident, work, *args):
        finished(db, ident, work, *args)
        live.remove(work.path)

    monkeypatch.setattr(harvest.store, "claim", claim)
    monkeypatch.setattr(harvest.store, "finish", finish)

    def run(budget):
        return harvest.run(
            tmp_path,
            list(costs),
            ["200031000:15000:observe"],
            4,
            0,
            False,
            False,
            retain=True,
            checkpoint=True,
            memory_mib=costs,
            budget_mib=budget,
        )

    assert run(6)
    assert samples == [(1, 4), (1, 4), (2, 5), (3, 6), (1, 1), (1, 1)]
    assert not live
    progress.write(clock, {"worker_limit": 2})
    assert run(4)
    assert len(samples) == 6
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select attempts,state,count(*) from work group by 1,2").fetchall() == [
            (1, "done", 6)
        ]
        assert db.execute("select count(distinct recording) from observations").fetchone() == (6,)


@pytest.mark.parametrize(
    ("budget", "cost"), [(1, 2), (2, 0), (0, 1), (None, 1), (1, None), (True, 1), (1, True)]
)
def test_impossible_budget_rejected_before_claim(tmp_path, budget, cost):
    path = tmp_path / "source.sigmf-meta"
    with pytest.raises(ValueError, match="memory"):
        harvest.run(
            tmp_path,
            [path],
            ["200031000:15000:pocsag"],
            4,
            0,
            False,
            False,
            memory_mib={path: cost} if cost is not None else {},
            budget_mib=budget,
        )
    assert not (tmp_path / "harvest.db").exists()


def test_resume_changes_admission_without_changing_the_pin(tmp_path, monkeypatch):
    clock = tmp_path / "clock.json"
    frozen = False

    def manager(action, *args, **kwargs):
        nonlocal frozen
        if action == "show":
            return (
                "ActiveState=active\nFreezerState=frozen\n" if frozen else "ActiveState=inactive\n"
            )
        if action == "thaw":
            assert progress.read(clock)["worker_limit"] == 2
            frozen = False
        if action == "freeze":
            frozen = True

    monkeypatch.setattr(service, "system", manager)
    monkeypatch.setattr(service.subprocess, "run", lambda *args, **kwargs: None)

    def control(action, limit=None):
        return service.control(
            tmp_path, "example.service", action, ["reader"], {"workers": 4}, worker_limit=limit
        )

    control("start", 3)
    assert progress.read(clock)["worker_limit"] == 3
    pin = progress.read(tmp_path / "launch.json")
    frozen = True
    progress.write(clock, {"frozen": 1, "offset": 0, "worker_limit": 3})
    with pytest.raises(ValueError, match="worker"):
        control("resume", 5)
    assert frozen and progress.read(clock)["worker_limit"] == 3
    assert control("resume", 2)["state"] == "running"
    assert not frozen
    assert control("resume")["state"] == "running"
    assert progress.read(clock) == {"offset": 0, "worker_limit": 2}
    assert progress.read(tmp_path / "launch.json") == pin
