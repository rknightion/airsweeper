"""Exercise the cluster module entry point without a live queue."""

import json
import os
import re
import runpy
import subprocess
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from airsweeper.harvest import bundles, leases, recording
from airsweeper.synth.scene import mix, write_scene

MODULE = "airsweeper.harvest.cluster"
PRIVATE = "synthetic private payload"


@pytest.fixture
def node(tmp_path):
    plan = tmp_path / "plan.jsonl"
    entry = {
        "metadata": str(tmp_path / "example.sigmf-meta"),
        "channels": ["200000000:10000:observe"],
        "memory_mib": 512,
    }
    plan.write_text(json.dumps(entry) + "\n")
    dsn = tmp_path / "dsn"
    dsn.write_text("synthetic")
    dsn.chmod(0o600)
    cfg = {
        "node": "auditor",
        "plan": str(plan),
        "dsn_file": str(dsn),
        "spool": str(tmp_path / "spool"),
        "results": str(tmp_path / "results"),
        "budget_mib": 1024,
        "workers": 1,
        "threads": 1,
        "copy_slots": 1,
        "lease_seconds": 10,
        "floor_bytes": 0,
        "result_floor_bytes": 0,
        "release": "synthetic",
    }
    return tmp_path / "node.json", cfg, plan, entry


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", MODULE, *args],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def test_cluster_cli_settings_names_the_key(node):
    path, cfg, _, _ = node
    del cfg["dsn_file"]
    path.write_text(json.dumps(cfg))
    result = cli(str(path), "status")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "missing node setting: dsn_file\n"
    for key in ("dsn_file", "node", "lease_seconds", "floor_bytes"):
        path.write_text(json.dumps(cfg | {"dsn_file": "/unused", key: PRIVATE}))
        result = cli(str(path), "status")
        assert result.returncode == 1
        assert key in result.stderr
        assert PRIVATE not in result.stderr


def test_cluster_cli_help():
    result = cli("--help")
    assert result.returncode == 0
    for action in (
        "reference-build",
        "reference-check",
        "seed",
        "adopt",
        "status",
        "run",
        "pause",
        "resume",
        "drain",
        "stop",
        "release",
        "retry",
        "reject",
        "hold-load",
        "allow-load",
        "audit",
        "verify",
        "load",
        "conversations",
        "finalise",
    ):
        assert re.search(rf"(?m)^  {action} +\S", result.stdout), action
    for option in ("kept", "all", "legacy", "ordinal", "node", "memory-mib", "clips"):
        description = rf"(?m)^  --{option}(?: \S+)?(?: {{2,}}|\n {{4,}})\S"
        assert re.search(description, result.stdout), option


@pytest.mark.parametrize(
    ("args", "options"),
    [
        (("status", "--memory-mib", "512"), ("--memory-mib",)),
        (("pause", "--node", "producer", "--all"), ("--node", "--all")),
        (("load", "--legacy", "old.db", "--clips", "clips.db"), ("--legacy", "--clips")),
        (("pause", "--node", PRIVATE), ("--node",)),
    ],
)
def test_cluster_cli_refused_options(args, options):
    result = cli("unused.json", *args)
    assert result.returncode == 2
    detail = result.stderr.splitlines()[-1]
    assert all(option in detail for option in options)
    assert PRIVATE not in detail


class Queue:
    """The driver seam: return queue rows and record the committed control values."""

    def __init__(self, result=None):
        self.result = result
        self.controls = {"": ("resume", False)} if result else {}

    def execute(self, sql, params: tuple = ()):
        if sql == "SELECT to_regclass('radio.harvest_move')":
            return SimpleNamespace(fetchone=lambda: (None,))
        if "SELECT state,count(*)" in sql:
            return []
        if "SELECT node,mode" in sql:
            return [
                (name, mode) for name, (mode, _) in self.controls.items() if name in ("", params[1])
            ]
        if "SELECT node,artifact,digest" in sql:
            return SimpleNamespace(fetchone=lambda: self.result)
        if "SELECT 1 FROM radio.harvest_control" in sql:
            return SimpleNamespace(fetchone=lambda: (1,) if "" in self.controls else None)
        if "INSERT INTO radio.harvest_control" in sql:
            _, name, value = params
            mode, hold = self.controls.get(name, ("resume", False))
            self.controls[name] = (mode, value) if "hold_load" in sql else (value, hold)
            return None
        raise AssertionError("unexpected queue query")

    def transaction(self):
        return nullcontext()


def module_error(monkeypatch, path, connect, *args):
    # Run the -m entry point in-process to replace only the database driver.
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=connect))
    monkeypatch.setattr(sys, "argv", [MODULE, str(path), *args])
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    monkeypatch.setattr(os, "umask", lambda mode: 0o077)
    with pytest.raises(SystemExit) as result:
        runpy.run_module(MODULE, run_name="__main__")
    return result.value.code


def test_cluster_cli_unseeded_plan(node, monkeypatch):
    path, cfg, _, _ = node
    path.write_text(json.dumps(cfg))
    queue = Queue()
    assert module_error(monkeypatch, path, lambda *_a, **_kw: nullcontext(queue), "status") == (
        "plan has not been seeded"
    )


def test_cluster_cli_audit_mismatch(node, tmp_path, monkeypatch):
    path, cfg, plan, entry = node
    path.write_text(json.dumps(cfg))
    noise = mix([], 0, 48000, 1, np.random.default_rng(1))
    write_scene(tmp_path, "example", noise, 200000000, 48000)
    key, _ = leases.read_plan(plan, cfg["release"])
    target = tmp_path / "results" / key / "1" / "1"
    target.parent.mkdir(parents=True)
    # Seal a valid result for different work, so verification passes but the replay disagrees.
    recording.record(cfg, entry | {"channels": ["200008000:10000:observe"]}, target, target)
    queue = Queue(("producer", 1, bundles.sha(target / "manifest.json")))
    message = module_error(
        monkeypatch, path, lambda *_a, **_kw: nullcontext(queue), "audit", "--ordinal", "1"
    )
    assert queue.controls["producer"] == ("drain", True)
    for detail in (
        "recording audit mismatch",
        "drained",
        "held",
        "resume --node producer",
        "allow-load --node producer",
    ):
        assert detail in message


def test_cluster_cli_rejects_invalid_audit_owner(node, monkeypatch):
    path, cfg, _, _ = node
    path.write_text(json.dumps(cfg))
    queue = Queue((PRIVATE, 1, "unused"))
    message = module_error(
        monkeypatch, path, lambda *_a, **_kw: nullcontext(queue), "audit", "--ordinal", "1"
    )
    assert message == "invalid node label"
    assert queue.controls == {"": ("resume", False)}


class OperationalError(Exception):
    """Stand-in for a driver error without requiring the optional search extra."""


@pytest.mark.parametrize("error", [OperationalError, RuntimeError])
def test_cluster_cli_redacts_unexpected_error(node, monkeypatch, error):
    path, cfg, _, _ = node
    path.write_text(json.dumps(cfg))

    def connect(*_a, **_kw):
        raise error(PRIVATE)

    assert module_error(monkeypatch, path, connect, "status") == (
        f"Cluster command failed: {error.__name__}"
    )
