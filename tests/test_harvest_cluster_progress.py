"""Read worker progress through cluster status without a queue or a radio."""

import io
import json
import struct
import time
from contextlib import contextmanager, nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from opentelemetry.sdk import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import Gauge, InMemoryMetricReader

from airsweeper import telemetry
from airsweeper.harvest import cluster, leases, progress


class Queue:
    mode = "drain"
    state = "running"

    def transaction(self):
        return nullcontext()

    def execute(self, sql, params: tuple = ()):
        if sql.startswith("SELECT to_regclass("):
            return SimpleNamespace(fetchone=lambda: (None,))
        if sql.startswith("SELECT node,mode FROM"):
            return [("", self.mode)]
        if sql.startswith("UPDATE radio.harvest_job j SET heartbeat"):
            return [(1, 1)]
        if sql.startswith("UPDATE radio.harvest_job SET") and "state=CASE" in sql:
            assert params[:2] == (False, "done")
            assert params[7] == "test"
            self.state = "done"
            return SimpleNamespace(rowcount=1)
        if sql.startswith("SELECT state,count(*)"):
            return [(self.state, 1), ("loaded", 0)]
        if sql.startswith(("SELECT ordinal", "SELECT node,mode,hold_load")):
            return []
        if sql.startswith("SELECT node,state,count(*)"):
            return [("worker", self.state, 1)]
        raise AssertionError(sql)


@contextmanager
def worker_progress_gauge(monkeypatch, clock):
    """Read the real SDK gauge with a synthetic dispatch clock and no network."""
    reader = InMemoryMetricReader()

    def collect_in_memory(*, metric_readers, **kwargs):
        assert not metric_readers
        return MeterProvider(metric_readers=[reader], **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(metrics, "MeterProvider", collect_in_memory)
        mp.setattr(
            telemetry,
            "time",
            SimpleNamespace(monotonic=time.monotonic, time_ns=lambda: int(clock.wall) * 10**9),
        )
        run = telemetry._Run("radio-harvest", "main", cluster.__file__, set())
        providers = telemetry._Providers("radio-harvest", "main", run.tp, set())
        mp.setattr(telemetry, "_run", run)

        def read():
            # Drain the real queue synchronously rather than launching the dispatcher.
            while not run.q.empty():
                providers.consume(*run.q.get_nowait())
            data = reader.get_metrics_data()
            assert data is not None
            return {
                point.attributes["radio.slot"]: point.value
                for resource in data.resource_metrics
                for scope in resource.scope_metrics
                for metric in scope.metrics
                if metric.name == "radio.job.worker.last_progress"
                and isinstance(metric.data, Gauge)
                for point in metric.data.data_points
                if point.attributes is not None
            }

        try:
            yield read
        finally:
            providers.close(run.lost)


def test_cluster_local_progress(tmp_path, monkeypatch):
    clock = SimpleNamespace(tick=1000.0, wall=1_800_000_000.0)
    with worker_progress_gauge(monkeypatch, clock) as gauge:
        check_local_progress(tmp_path, monkeypatch, clock, gauge)


def check_local_progress(tmp_path, monkeypatch, clock, gauge):
    monkeypatch.setattr(
        cluster, "time", SimpleNamespace(monotonic=lambda: clock.tick, time=lambda: clock.wall)
    )
    pg = Queue()
    monkeypatch.setattr(cluster, "connect", lambda cfg: nullcontext(pg))

    path = tmp_path / "settings.json"
    plan_file = tmp_path / "plan.jsonl"
    progress.write(
        plan_file,
        {
            "metadata": str(tmp_path / "private-input.sigmf-meta"),
            "channels": ["200000000:15000:listen-am"],
            "memory_mib": 1,
        },
    )
    cfg = {
        "node": "worker",
        "plan": str(plan_file),
        "release": "synthetic",
        "spool": str(tmp_path / "spool"),
        "results": str(tmp_path / "results"),
        "dsn_file": str(tmp_path / "unused"),
        "workers": 1,
        "budget_mib": 1,
        "threads": 1,
        "copy_slots": 1,
        "lease_seconds": 30,
        "idle_seconds": 900,
        "timeout_seconds": 5000,
        "floor_bytes": 0,
        "result_floor_bytes": 0,
    }
    progress.write(path, cfg)
    plan, entries = leases.read_plan(plan_file, cfg["release"])
    spool = Path(cfg["spool"]) / plan
    root = spool / "1-1"
    root.mkdir(parents=True)
    proc = Mock(returncode=None)
    proc.poll.side_effect = lambda: proc.returncode
    monkeypatch.setattr(cluster.os, "killpg", Mock())
    active = {
        leases.Lease(1, 1, 1, 1): cluster.Child(root, proc, 1, began=clock.tick, last=clock.tick)
    }

    def advance(seconds):
        clock.tick += seconds
        clock.wall += seconds

    def status(config=path):
        out = io.StringIO()
        with redirect_stdout(out):
            cluster.command([str(config), "status"])
        raw = out.getvalue()
        assert "private-input" not in raw and str(tmp_path) not in raw
        return json.loads(raw)

    def sample():
        return cluster.supervise(pg, cfg, plan, entries, spool, active, None, False, False)

    def local(state, age, workers):
        assert status().get("local_progress") == {
            "state": state,
            "age_seconds": age,
            "workers": workers,
        }, "status did not report the expected local progress snapshot"

    def slot(windows, idle, waiting=False):
        return {
            "slot": 1,
            "windows": windows,
            "idle_seconds": idle,
            "waiting_for_publication": waiting,
        }

    (root / "clock").write_bytes(struct.pack("dd", clock.tick, 1))
    assert sample() == (False, False)
    local("fresh", 0, [slot(1, 0)])

    advance(2)
    (root / "clock").write_bytes(struct.pack("dd", clock.tick, 120))
    sample()
    local("fresh", 0, [slot(120, 0)])

    (root / "result").mkdir()
    progress.write(root / "result/manifest.json", {})
    advance(990)
    assert sample() == (False, False)
    local("fresh", 0, [slot(120, 990, True)])
    assert gauge() == {1: clock.wall - 990}, "worker gauge did not export a Unix timestamp"

    pg.mode = "pause"
    sample()
    advance(20)
    sample()
    local("fresh", 0, [slot(120, 990, True)])
    assert gauge() == {1: clock.wall - 990}
    pg.mode = "drain"
    sample()
    local("fresh", 0, [slot(120, 990, True)])

    advance(3)
    local("fresh", 3, [slot(120, 990, True)])
    advance(37)
    local("stale", 40, [])
    assert status()["running"] == 1

    remote = tmp_path / "remote.json"
    progress.write(remote, {**cfg, "spool": str(tmp_path / "empty-spool")})
    shared = status(remote)
    assert shared["local_progress"] == {"state": "absent", "age_seconds": None, "workers": []}
    assert shared["running"] == shared["total"] == 1
    assert shared["by_node"] == [["worker", "running", 1]]

    progress.write(spool / "status.json", {"sampled_at": clock.wall + 1, "workers": [slot(120, 0)]})
    local("stale", None, [])
    progress.write(
        spool / "status.json",
        {"sampled_at": clock.wall, "workers": [{**slot(120, 0), "path": "private-input"}]},
    )
    local("unavailable", 0, [])

    progress.write(root / "receipt.json", {"digest": "test"})
    sample()
    local("fresh", 0, [slot(120, 1030)])
    proc.returncode = 0
    assert sample() == (False, True)
    local("fresh", 0, [])
    assert status()["done"] == 1
    assert gauge() == {1: 0}
