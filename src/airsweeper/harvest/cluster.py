"""Optional distributed harvest. One process supervisor per private node spool."""

import argparse
import fcntl
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path

from airsweeper import listen_search, telemetry

from . import bundles, leases, progress, recording


def settings(path):
    cfg = json.loads(path.read_bytes())
    leases.node_name(cfg["node"])
    for key in ("spool", "plan", "results", "dsn_file"):
        if not Path(cfg[key]).is_absolute():
            raise ValueError("expected absolute paths")
    for key in ("workers", "budget_mib", "threads", "copy_slots", "lease_seconds"):
        if type(cfg[key]) is not int or cfg[key] < 1:
            raise ValueError("invalid node limits")
    if (
        cfg["lease_seconds"] < 5
        or cfg["workers"] > 64
        or cfg.get("reserve_bytes", 0) < 0
        or cfg.get("timeout_seconds", 194400) <= 0
        or type(cfg["gpu"]) is not bool
        or min(cfg["floor_bytes"], cfg["result_floor_bytes"]) < 0
    ):
        raise ValueError("invalid node settings")
    return cfg


def connect(cfg):
    driver = importlib.import_module("psycopg")
    return driver.connect(
        listen_search.private(Path(cfg["dsn_file"])),
        autocommit=True,
        connect_timeout=4,
        keepalives_idle=5,
        keepalives_interval=2,
        keepalives_count=3,
        tcp_user_timeout=12000,
    )


@dataclass
class Child:
    root: Path
    proc: subprocess.Popen
    slot: int
    paused: bool = False
    began: float = field(default_factory=time.monotonic)
    frozen: float = 0

    def signal(self, sig):
        with suppress(ProcessLookupError):
            os.killpg(self.proc.pid, sig)


def start(root, slot, lock):
    proc = subprocess.Popen(
        [sys.executable, "-BsP", "-m", "airsweeper.harvest.recording", str(root)],
        pass_fds=(lock.fileno(),),
        start_new_session=True,
    )
    return Child(root, proc, slot)


def setup(cfg, plan, entry, lease, slot, spool):
    root = spool / f"{lease.ordinal}-{lease.attempt}"
    root.mkdir(mode=0o700)
    target = Path(cfg["results"]) / plan / str(lease.ordinal) / str(lease.attempt)
    progress.write(root / "input.jsonl", entry)
    progress.write(
        root / "attempt.json",
        {"settings": cfg, "slot": slot, "lease": asdict(lease), "target": str(target)},
    )
    return root


def reconcile(pg, plan, cfg, root, lease):
    receipt = progress.read(root / "receipt.json")
    if not receipt:
        return False
    if leases.recover(pg, plan, cfg["node"], lease.ordinal, lease.attempt, receipt["digest"]):
        shutil.rmtree(root)
    else:
        root.rename(root.with_suffix(".stale"))
    return True


def recovery(pg, plan, cfg, spool, lock, active):
    """Resume publication after supervisor death, including a lost commit response."""
    for path in sorted(spool.glob("*/attempt.json")):
        root = path.parent
        if root.suffix:
            continue
        spec = progress.read(path)
        lease = leases.Lease(**spec["lease"])
        if lease in active or reconcile(pg, plan, cfg, root, lease):
            continue
        if (root / "result/manifest.json").exists():
            if len(active) >= cfg["workers"]:
                return False
            active[lease] = start(root, spec["slot"], lock)
        else:
            leases.finish(pg, plan, cfg["node"], lease.ordinal, lease.attempt)
            root.rename(root.with_suffix(".interrupted"))
    return True


def supervise(pg, cfg, plan, entries, spool, active, lock, restoring):
    """No database transaction spans a child, a file transfer or waiting for a result."""
    node = cfg["node"]
    mode = leases.mode_of(pg, plan, node)
    leases.heartbeat(pg, plan, cfg, active)
    for lease, child in list(active.items()):
        timeout = False
        if child.proc.poll() is None:
            if child.paused != (mode == "pause"):
                if child.paused:
                    child.began += time.monotonic() - child.frozen
                else:
                    child.frozen = time.monotonic()
                child.paused = not child.paused
                child.signal(signal.SIGSTOP if child.paused else signal.SIGCONT)
            timeout = (
                not child.paused
                and time.monotonic() - child.began > cfg.get("timeout_seconds", 194400)
                and not (child.root / "result/manifest.json").exists()
            )
            if mode != "stop" and not timeout:
                continue
            child.signal(signal.SIGKILL)
            child.proc.wait(timeout=10)
        root = child.root
        if not reconcile(pg, plan, cfg, root, lease):
            if (root / "result/manifest.json").exists() and not (root / "error.json").exists():
                if mode != "stop":
                    active[lease] = start(root, child.slot, lock)
                    continue
            else:
                error = "Timeout" if timeout else progress.read(root / "error.json").get("error")
                if not error and lease.attempt >= 3 and mode != "stop":
                    error = "WorkerExit"
                leases.finish(pg, plan, node, lease.ordinal, lease.attempt, error=error)
                root.rename(root.with_suffix(".interrupted"))
        del active[lease]
    if restoring and mode in ("resume", "drain"):
        restoring = not recovery(pg, plan, cfg, spool, lock, active)
    while not restoring and mode == "resume" and len(active) < cfg["workers"]:
        if shutil.disk_usage(spool).free <= cfg["floor_bytes"] + (1 + len(active)) * cfg.get(
            "reserve_bytes", 0
        ):
            break
        lease = leases.claim(pg, plan, cfg, active)
        if not lease:
            break
        slots = {child.slot for child in active.values()}
        slot = next(n for n in range(1, cfg["workers"] + 1) if n not in slots)
        root = setup(cfg, plan, entries[lease.ordinal - 1], lease, slot, spool)
        active[lease] = start(root, slot, lock)
    stats = leases.counts(pg, plan)
    stats.update(mode=mode, local_open=len(active))
    progress.write(spool / "status.json", stats)
    telemetry.update(
        files_done=stats.get("done", 0),
        files_open=len(active),
        files_waiting=len(entries) - stats.get("done", 0),
        paused=int(mode == "pause"),
    )
    return restoring, mode == "stop" or (
        not active
        and not restoring
        and (mode == "drain" or (not stats.get("running") and not stats.get("ready")))
    )


def run(cfg, plan, entries):
    driver = importlib.import_module("psycopg")
    spool = Path(cfg["spool"]) / plan
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.environ["AIRSWEEPER_HARVEST_NODE"] = cfg["node"]
    telemetry.init("radio-harvest", source=__file__)
    active = {}
    pg = None
    restoring = True
    began = time.monotonic()
    initial = None
    with (spool / "node.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            while True:
                try:
                    if pg is None:
                        pg = connect(cfg)
                        pg.execute("SET statement_timeout='10s'")
                    restoring, done = supervise(
                        pg, cfg, plan, entries, spool, active, lock, restoring
                    )
                    if telemetry.enabled():
                        (remaining,) = pg.execute(
                            "SELECT coalesce(sum(cost),0) FROM radio.harvest_job WHERE plan=%s AND state<>'done'",
                            (plan,),
                        ).fetchone()
                        if initial is None:
                            initial = remaining
                        speed = max(0, initial - remaining) / max(1, time.monotonic() - began)
                        telemetry.update(
                            seconds_waiting=remaining,
                            speed=speed,
                            finish_time=time.time() + remaining / speed
                            if speed and remaining
                            else 0,
                        )
                    if done:
                        return
                except driver.OperationalError, driver.InterfaceError:
                    if pg is not None:
                        pg.close()
                    pg = None
                    print("Queue unavailable, retaining local results", file=sys.stderr, flush=True)
                time.sleep(min(0.5 if active and pg else 3, cfg["lease_seconds"] / 4))
        finally:
            if pg is not None:
                pg.close()
            for child in active.values():
                child.signal(signal.SIGKILL)
                child.proc.wait(timeout=10)


def audit(cfg, plan, entries, ordinal, pg):
    entry = entries[ordinal - 1]
    found = pg.execute(
        """SELECT node,artifact,digest FROM radio.harvest_job
        WHERE plan=%s AND ordinal=%s AND state='done'""",
        (plan, ordinal),
    ).fetchone()
    if (
        not found
        or not found[1]
        or found[0] == cfg["node"]
        or entry.get("only_node", cfg["node"]) != cfg["node"]
        or (entry.get("gpu") and not cfg["gpu"])
        or entry["memory_mib"] > cfg["budget_mib"]
        or entry.get("sensor_workers", 1) > cfg["threads"]
    ):
        raise ValueError("need a completed recording from another compatible node")
    target = Path(cfg["results"]) / plan / str(ordinal) / str(found[1])
    bundles.verify(target, found[2])
    spool = Path(cfg["spool"]) / plan
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (spool / "node.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=spool) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if shutil.disk_usage(spool).free <= cfg["floor_bytes"] + cfg.get("reserve_bytes", 0):
            raise ValueError("audit disk floor")
        folder = Path(tmp) / "result"
        progress.write(folder.parent / "input.jsonl", entry)
        with recording.prepare(cfg, entry, folder):
            recording.record(cfg, entry, folder, folder)
        if bundles.audit_hash(folder) != bundles.audit_hash(target):
            raise ValueError("recording audit mismatch")
        print("audit matched")


def command(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("settings", type=Path)
    parser.add_argument(
        "action",
        choices=(
            "seed",
            "run",
            "status",
            "resume",
            "pause",
            "drain",
            "stop",
            "load",
            "conversations",
            "audit",
            "verify",
            "retry",
        ),
    )
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--legacy", type=Path)
    parser.add_argument("--ordinal", type=int)
    args = parser.parse_args(argv)
    cfg = settings(args.settings)
    plan, entries = leases.read_plan(Path(cfg["plan"]), cfg["release"])
    if args.action == "run":
        run(cfg, plan, entries)
        return
    with connect(cfg) as pg:
        if args.action == "seed":
            prior = bundles.carry_over(args.legacy.absolute(), entries) if args.legacy else {}
            leases.seed(pg, plan, entries, prior)
        elif args.action == "audit":
            if not args.ordinal or not 1 <= args.ordinal <= len(entries):
                parser.error("provide an ordinal in the plan")
            audit(cfg, plan, entries, args.ordinal, pg)
        elif args.action in ("load", "verify"):
            from . import replica

            replica.consume(pg, cfg, plan, args.legacy, args.action == "load", args.ordinal)
        elif args.action == "conversations":
            from airsweeper.listen_conversations import rebuild

            listen_search.initialise(pg)
            with pg.transaction():
                pg.execute("SELECT pg_advisory_xact_lock(119323301)")
                if leases.counts(pg, plan)["loaded"] != len(entries):
                    raise ValueError("finish loading this plan first")
                rebuild(pg, replica=True)
        elif args.action == "retry":
            if not args.ordinal:
                parser.error("provide a failed ordinal")
            pg.execute(
                """UPDATE radio.harvest_job SET state='ready',error=NULL
                WHERE plan=%s AND ordinal=%s AND state='error'""",
                (plan, args.ordinal),
            )
        elif args.action != "status":
            leases.control(pg, plan, "" if args.all else cfg["node"], args.action)
        stats = leases.counts(pg, plan)
        stats.update(mode=leases.mode_of(pg, plan, cfg["node"]), plan=plan, total=len(entries))
        if args.action == "status":
            stats["failed_ordinals"] = [
                r[0]
                for r in pg.execute(
                    "SELECT ordinal FROM radio.harvest_job WHERE plan=%s AND state='error' ORDER BY ordinal",
                    (plan,),
                )
            ]
            stats["by_node"] = list(
                pg.execute(
                    "SELECT node,state,count(*) FROM radio.harvest_job WHERE plan=%s GROUP BY node,state ORDER BY node,state",
                    (plan,),
                )
            )
        print(json.dumps(stats))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        command()
    except Exception as error:  # noqa: BLE001 - database errors can include private rows
        sys.exit("Cluster command failed: " + type(error).__name__)
