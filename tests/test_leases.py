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
        "gpu": False,
    }
    other = dict(cfg, node="second")
    leases.seed(
        a,
        "p",
        [
            {"memory_mib": 6, "only_node": "first"},
            {"memory_mib": 4},
            {"memory_mib": 1, "sensor_workers": 2},
            {"memory_mib": 2, "gpu": True},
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
        newer = leases.claim(a, "p", cfg, [])
        assert newer and newer.attempt == 2 and newer.ordinal == 2
        assert not leases.recover(b, "p", "second", 2, 1, "old")
        assert leases.finish(a, "p", "first", 2, 2, digest="fresh")
        assert leases.finish(a, "p", "first", 2, 2, digest="fresh")
        leases.control(b, "p", "second", "drain")
        assert not leases.claim(b, "p", other, [])
        assert leases.finish(a, "p", "first", 1, 1)
        assert leases.claim(a, "p", cfg, []) == leases.Lease(1, 2, 6, 1, 0)
        a.execute("UPDATE radio.harvest_job SET expires=now() WHERE ordinal=1")
        assert not leases.finish(a, "p", "first", 1, 2, digest="late")
        assert leases.recover(a, "p", "first", 1, 2, "late")
        assert leases.claim(a, "p", cfg, []) == leases.Lease(3, 1, 1, 2, 1)
        assert not leases.claim(a, "p", cfg, [])
        assert leases.counts(b, "p") == {"done": 2, "running": 1, "ready": 1, "loaded": 0}
        assert a.execute("SELECT digest FROM radio.harvest_job WHERE ordinal=2").fetchone() == (
            "fresh",
        )
        with pytest.raises(importlib.import_module("psycopg").errors.UniqueViolation):
            leases.seed(a, "p", [], {})
