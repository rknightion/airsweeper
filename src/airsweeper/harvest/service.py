"""Control the single user service containing the reader and all of its children."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

from .progress import read, write


def identity(command, settings, sources, *, package=None):
    digest = hashlib.sha256(json.dumps([command, settings], sort_keys=True).encode())
    package = package or Path(__file__).resolve().parent.parent
    for path in sorted([*package.rglob("*.py"), *sources]):
        digest.update(
            os.fsencode(path.relative_to(package) if path.is_relative_to(package) else path)
        )
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def upgrade(
    folder,
    unit,
    command,
    settings,
    sources,
    *,
    previous_package,
    previous_builds,
    previous_command=None,
    previous_sources=None,
):
    """Explicitly approve a replacement while stopped. This never starts a unit."""
    from . import store

    manifest = folder / "launch.json"
    path = folder / "harvest.db"
    with (
        (folder / "control.lock").open("a") as control_lock,
        (folder / "harvest.lock").open("a") as writer_lock,
    ):
        for lock in (control_lock, writer_lock):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = system("show", unit, "-p", "ActiveState")
        if (
            "ActiveState=inactive" not in state.splitlines()
            or read(folder / "progress.json").get("state") != "stopped"
        ):
            raise ValueError("upgrade requires a stopped service")
        launch = read(manifest)
        old_sources = sources if previous_sources is None else previous_sources
        prior = identity(
            previous_command or command, settings, old_sources, package=previous_package
        )
        if launch.get("sha256") != prior:
            raise ValueError("previous launch does not match")

        def assets(paths):
            return sorted(
                (p.name, hashlib.sha256(p.read_bytes()).digest())
                for p in paths
                if p.suffix != ".py"
            )

        if assets(old_sources) != assets(sources):
            raise ValueError("input plan or external tools changed")
        current = identity(command, settings, sources)
        if current == prior:
            raise ValueError("no change to the pinned reader")
        history = launch.get("history", [])
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            last = db.execute("select max(id) from runs").fetchone()[0]
            names = {r[0] for r in db.execute("select distinct decoder from work")}
        if not last or not names or not names <= previous_builds.keys():
            raise ValueError("missing previous reader builds")
        history.append(
            {
                "pin": prior,
                "through": last,
                "builds": {name: previous_builds[name] for name in names},
            }
        )
        store.compatible(path, names, history, previous_only=True)
        write(manifest, {"sha256": current, "history": history})
        return current


def system(*args, timeout=60):
    return subprocess.run(
        ["systemctl", "--user", *args], check=True, timeout=timeout, capture_output=True, text=True
    ).stdout


def stopped(state):
    if "total" in state:
        state["waiting"] = state["total"] - state["done"]
    state.update(state="stopped", open=0, workers=[])


def control(
    folder,
    unit,
    action,
    command,
    settings,
    *,
    sources=(),
    env=None,
    properties=(),
    worker_limit=None,
):
    """Pin a launch, or resume exactly the same arguments, code and settings."""
    if action not in {"start", "pause", "stop", "resume", "status"}:
        raise ValueError("unknown service action")
    if worker_limit is not None and (
        action not in {"start", "resume"}
        or type(worker_limit) is not int
        or not 1 <= worker_limit <= settings.get("workers", 0)
    ):
        raise ValueError("expected a worker limit within the pinned worker count")
    if action == "status" and not folder.exists():
        return {"state": "new"}
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (folder / "control.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = read(folder / "progress.json")
        clock = folder / "clock.json"
        snapshot = read(clock)
        manifest = folder / "launch.json"
        fields = dict(
            s.split("=", 1)
            for s in system("show", unit, "-p", "ActiveState", "-p", "FreezerState").splitlines()
            if "=" in s
        )
        active = fields.get("ActiveState") in {"active", "activating", "deactivating", "reloading"}
        frozen = fields.get("FreezerState") == "frozen"
        if action == "status":
            if active:
                state["state"] = "paused" if frozen else "running"
            elif state.get("state") not in ("failed", "complete"):
                stopped(state)
            return state
        if action == "stop":
            if active:
                if frozen:
                    system("thaw", unit)
                system("stop", unit, timeout=110)
            state = read(folder / "progress.json")
            if state.get("state") != "complete":
                stopped(state)
        elif action == "pause":
            if not active:
                raise ValueError("service is stopped")
            if not frozen:
                system("freeze", unit)
                snapshot["frozen"] = time.monotonic()
                write(clock, snapshot)
            state = read(folder / "progress.json")
            state["state"] = "paused"
        else:
            if action == "start" and (active or manifest.exists()):
                raise ValueError("existing run, use resume")
            if action == "resume" and not manifest.exists():
                raise ValueError("no pinned run to resume")
            pin = identity(command, settings, sources)
            if manifest.exists() and read(manifest).get("sha256") != pin:
                raise ValueError(
                    "reader code or settings changed, restore the pinned version or use a fresh folder"
                )
            if worker_limit is not None:
                if active and not frozen:
                    raise ValueError("pause before changing the worker limit")
                snapshot["worker_limit"] = worker_limit
            if active:
                if frozen:
                    snapshot["offset"] = (
                        snapshot.get("offset", 0) + time.monotonic() - snapshot.pop("frozen")
                    )
                    write(clock, snapshot)
                    system("thaw", unit)
                return {**state, "state": "running"}
            if not manifest.exists():
                write(manifest, {"sha256": pin})
            if read(manifest).get("history"):
                env = {**(env or {}), "AIRSWEEPER_HARVEST_PIN": pin}
            # Keep a lowered limit over a stop, but reset the monotonic clock.
            fresh = {"offset": 0}
            if "worker_limit" in snapshot:
                fresh["worker_limit"] = snapshot["worker_limit"]
            write(clock, fresh)
            write(folder / "progress.json", {**state, "state": "starting"})
            options = [
                "systemd-run",
                "--user",
                "--collect",
                "--unit=" + unit,
                "--working-directory=" + str(folder),
                "--property=KillMode=control-group",
                "--property=TimeoutStopSec=90",
                "--property=UMask=0077",
                "--property=LimitCORE=0",
                "--property=Nice=15",
                "--setenv=AIRSWEEPER_RUN_CLOCK=" + str(clock),
            ]
            options.extend("--property=" + value for value in properties)
            options.extend("--setenv=" + k + "=" + v for k, v in (env or {}).items())
            subprocess.run([*options, "--", *command], check=True, timeout=45, capture_output=True)
            return {**state, "state": "running"}
        write(folder / "progress.json", state)
        return state
