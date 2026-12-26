"""Independent connections to a disposable PostgreSQL server."""

import importlib

import pytest

from airsweeper.harvest import leases

pytest_plugins = ["tests.test_listen_search"]


def test_fencing_and_controls(postgres):
    a, dsn = postgres
    cfg = {
        "node": "first",
        "workers": 3,
        "budget_mib": 9,
        "threads": 3,
        "lease_seconds": 5,
    }
    other = dict(cfg, node="second")
    leases.seed(
        a,
        "p",
        [
            {"memory_mib": 6, "only_node": "first"},
            {"memory_mib": 4},
            {"memory_mib": 9, "sensor_workers": 2},
            {"memory_mib": 10},
        ],
        {},
    )
    assert leases.claim(a, "p", cfg, []) is None
    leases.control(a, "p", "", "resume")
    with importlib.import_module("psycopg").connect(dsn.read_text(), autocommit=True) as b:
        with a.transaction():
            one = leases.claim(a, "p", cfg, [])
            assert one and one.ordinal == 1
            two = leases.claim(b, "p", other, [])
            assert two and two.ordinal == 2
        assert leases.claim(a, "p", cfg, [one]) is None
        assert leases.heartbeat(a, "p", cfg, [one, two]) == {(1, 1)}
        a.execute("UPDATE radio.harvest_job SET expires=now() WHERE ordinal=2")
        newer = leases.claim(a, "p", cfg, [], takeover=True)
        assert newer and newer.attempt == 2 and newer.ordinal == 2
        assert not leases.recover(b, "p", "second", 2, 1, "old")
        assert leases.finish(a, "p", "first", 2, 2, digest="fresh")
        assert leases.finish(a, "p", "first", 2, 2, digest="fresh")
        leases.control(b, "p", "second", "drain")
        assert not leases.claim(b, "p", other, [])
        assert leases.finish(a, "p", "first", 1, 1)
        assert leases.claim(a, "p", cfg, []) == leases.Lease(1, 2, 6, 1)
        a.execute("UPDATE radio.harvest_job SET expires=now() WHERE ordinal=1")
        assert leases.heartbeat(a, "p", cfg, [leases.Lease(1, 2, 6, 1)]) == {(1, 2)}
        assert leases.recover(a, "p", "first", 1, 2, "late")
        assert leases.claim(a, "p", cfg, []) == leases.Lease(3, 1, 9, 2)
        assert not leases.claim(a, "p", cfg, [])
        assert leases.counts(b, "p") == {"done": 2, "running": 1, "ready": 1, "loaded": 0}
        assert a.execute("SELECT digest FROM radio.harvest_job WHERE ordinal=2").fetchone() == (
            "fresh",
        )
        with pytest.raises(importlib.import_module("psycopg").errors.UniqueViolation):
            leases.seed(a, "p", [], {})


def test_reservations_and_retry(postgres):
    pg, _ = postgres
    cfg = {"node": "a", "workers": 3, "threads": 4, "budget_mib": 8, "lease_seconds": 5}
    b = dict(cfg, node="b")
    nodes = {"a": cfg, "b": b}
    rows = [
        {"memory_mib": 1},
        {"memory_mib": 8, "sensor_workers": 4},
        {"memory_mib": 1, "only_node": "a"},
        {"memory_mib": 2},
    ]
    with pytest.raises(ValueError, match="eligible"):
        leases.seed(pg, "p", [*rows, {"memory_mib": 9}], {}, nodes=nodes)
    leases.seed(pg, "p", rows, {}, nodes=nodes, kept=[1])
    leases.control(pg, "p", "", "resume")
    own = leases.claim(pg, "p", cfg, [])
    assert own.ordinal == 3
    assert not leases.claim(pg, "p", cfg, [own])
    with pytest.raises(ValueError, match="unexpected"):
        leases.adopt(pg, "p", {2: ("legacy", 1)})
    assert leases.counts(pg, "p")["kept"] == 1
    leases.adopt(pg, "p", {1: ("legacy", 1)})
    assert leases.finish(pg, "p", "a", 3, 1, stopped=True)
    assert leases.claim(pg, "p", cfg, []).ordinal == 3
    assert leases.release(pg, "p", "a") == 1
    assert not leases.finish(pg, "p", "a", 3, 2, digest="old")
    for n in range(3):
        assert leases.claim(pg, "p", cfg, []).ordinal == 3
        assert leases.finish(pg, "p", "a", 3, n + 3, crash=True)
    assert pg.execute(
        "SELECT state,error,crashes FROM radio.harvest_job WHERE ordinal=3"
    ).fetchone() == ("error", "WorkerExit", 3)
    leases.retry(pg, "p", 3, nodes)
    assert leases.claim(pg, "p", cfg, []).ordinal == 3
    assert leases.finish(pg, "p", "a", 3, 6, error="MemoryKill")
    with pytest.raises(ValueError, match="raise"):
        leases.retry(pg, "p", 3, nodes)
    leases.retry(pg, "p", 3, nodes, memory=4)
    assert leases.claim(pg, "p", cfg, []).memory == 4
    two = leases.claim(pg, "p", b, [])
    assert two.ordinal == 2
    pg.execute("UPDATE radio.harvest_job SET expires=now() WHERE ordinal=2")
    four = leases.claim(pg, "p", cfg, [])
    assert four.ordinal == 4
    assert leases.heartbeat(pg, "p", b, [two]) == {(2, 1)}
    assert leases.finish(pg, "p", "a", 4, 1, stopped=True)
    assert not leases.claim(pg, "p", b, [])
    assert leases.release(pg, "p", "a") == 2
    assert leases.claim(pg, "p", b, []).ordinal == 4
    assert leases.metrics(pg, "p", "a")["seconds_total"] == 0
    with pytest.raises(ValueError, match="choose"):
        leases.reject(pg, "p", None, None)


def test_memory_and_deadline(postgres, tmp_path, monkeypatch):
    import signal
    from unittest.mock import MagicMock

    from airsweeper.harvest import cluster

    pg, _ = postgres
    cfg = {"node": "a", "workers": 1, "threads": 1, "budget_mib": 1, "lease_seconds": 5}
    leases.seed(pg, "p", [{"memory_mib": 1}], {})
    for n in range(2):
        leases.control(pg, "p", "", "resume")
        lease = leases.claim(pg, "p", cfg, [])
        leases.control(pg, "p", "", "drain")
        root = tmp_path / f"1-{n + 1}"
        root.mkdir()
        proc = MagicMock(
            returncode=-signal.SIGKILL, poll=lambda n=n: None if n == 0 else -signal.SIGKILL
        )
        child = cluster.Child(root, proc, 1, last=0, began=-4000)
        active = {lease: child}
        killed = []
        monkeypatch.setattr(cluster, "memory_kills", lambda n=n: n)
        monkeypatch.setattr(cluster, "reap", killed.append)
        assert cluster.supervise(pg, cfg, "p", [{}], tmp_path, active, None, False, False) == (
            False,
            True,
        )
        assert not active
        assert killed == ([child] if n == 0 else [])
        assert pg.execute("SELECT state,error,crashes FROM radio.harvest_job").fetchone() == (
            ("ready", None, 1) if n == 0 else ("error", "MemoryKill", 1)
        )
