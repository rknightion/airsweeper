"""Optional distributed harvest. One process supervisor per private node spool."""

import argparse
import fcntl
import importlib
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path

from airsweeper import listen_search, telemetry

from . import bundles, leases, progress, recording


def settings(path, *, reference=False):
    cfg = json.loads(path.read_bytes())
    if not isinstance(cfg, dict):
        raise leases.PlanError("node settings must be a JSON object")
    paths = ("spool", "plan", "results", "dsn_file")
    if reference or cfg.get("reference_plan") or cfg.get("reference_results"):
        paths += ("reference_plan", "reference_results")
    minimums = {
        "workers": 1,
        "budget_mib": 1,
        "threads": 1,
        "copy_slots": 1,
        "lease_seconds": 5,
        "floor_bytes": 0,
        "result_floor_bytes": 0,
    }
    for key in ("node", "release", *paths, *minimums):
        if key not in cfg:
            raise leases.PlanError(f"missing node setting: {key}")
    leases.node_name(cfg["node"])
    if not isinstance(cfg["release"], str) or not cfg["release"]:
        raise leases.PlanError("release must be a non-empty string")
    for key in paths:
        if not isinstance(cfg[key], str) or not Path(cfg[key]).is_absolute():
            raise leases.PlanError(f"{key} must be an absolute path")
    for key, minimum in {**minimums, "reserve_bytes": 0}.items():
        value = cfg.get(key, 0)
        if type(value) is not int or value < minimum:
            raise leases.PlanError(f"{key} must be an integer of at least {minimum}")
    if cfg["workers"] > 64:
        raise leases.PlanError("workers must be at most 64")
    for key in ("timeout_seconds", "idle_seconds"):
        if key in cfg and (type(cfg[key]) not in (int, float) or not cfg[key] > 0):
            raise leases.PlanError(f"{key} must be positive")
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
    oom: int = 0
    last: float = field(default_factory=time.monotonic)
    tick: float = 0
    windows: int = 0

    def read_clock(self):
        with suppress(FileNotFoundError):
            data = (self.root / "clock").read_bytes()
            if len(data) == 16:
                tick, windows = struct.unpack("dd", data)
                if 0 <= windows < 2**53 and windows.is_integer():
                    self.windows = int(windows)
                return tick
        return None

    def stalled(self, cfg):
        tick = self.read_clock()
        if tick is not None and tick != self.tick:
            self.last = time.monotonic()
            self.tick = tick
        return time.monotonic() - self.last > cfg.get(
            "idle_seconds", 1500
        ) or time.monotonic() - self.began > cfg.get("timeout_seconds", 3600)

    def snapshot(self, now):
        idle = max(0.0, (self.frozen if self.paused else now) - self.last)
        if self.paused and (tick := self.read_clock()) is not None and tick != self.tick:
            # Count progress since the preceding poll without moving the stall clock.
            idle = 0.0
        return {
            "slot": self.slot,
            "windows": self.windows,
            "idle_seconds": idle,
            "waiting_for_publication": (self.root / "result/manifest.json").exists()
            and not (self.root / "receipt.json").exists(),
        }

    def signal(self, sig):
        with suppress(ProcessLookupError):
            os.killpg(self.proc.pid, sig)


def start(root, slot, lock):
    oom = memory_kills()
    proc = subprocess.Popen(
        [sys.executable, "-BsP", "-m", "airsweeper.harvest.recording", str(root)],
        pass_fds=(lock.fileno(),),
        start_new_session=True,
    )
    return Child(root, proc, slot, oom=oom)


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
    if leases.recover(
        pg,
        plan,
        cfg["node"],
        lease.ordinal,
        lease.attempt,
        receipt["digest"],
        fetched=receipt.get("fetched", 0),
        published=receipt.get("published", 0),
    ):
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
            if not leases.heartbeat(pg, plan, cfg, [lease]):
                root.rename(root.with_suffix(".stale"))
                continue
            if len(active) >= cfg["workers"]:
                return False
            active[lease] = start(root, spec["slot"], lock)
        else:
            leases.finish(pg, plan, cfg["node"], lease.ordinal, lease.attempt, stopped=True)
            root.rename(root.with_suffix(".interrupted"))
    return True


def reap(child):
    child.signal(signal.SIGKILL)
    child.proc.wait(timeout=10)


def freeze(child, paused):
    if child.paused == paused:
        return
    if child.paused:
        child.began += time.monotonic() - child.frozen
        child.last += time.monotonic() - child.frozen
    else:
        child.frozen = time.monotonic()
    child.paused = paused
    child.signal(signal.SIGSTOP if paused else signal.SIGCONT)


def memory_kills():
    """Use the cgroup v2 OOM counter to distinguish an operator kill from a memory kill."""
    try:
        group = Path("/proc/self/cgroup").read_text().split("0::")[1].splitlines()[0]
        base = Path("/sys/fs/cgroup")
        events = base / group.lstrip("/") / "memory.events"
        if not events.exists():
            events = base / "memory.events"
        return int(dict(line.split() for line in events.read_text().splitlines())["oom_kill"])
    except OSError, KeyError, IndexError, ValueError:
        return 0


def clean_marks(pg, plan, spool, active, cfg):
    leftovers = [p for p in spool.iterdir() if p.suffix in (".stale", ".interrupted")]
    pending = (
        {int(p.name) for p in (spool / "marks").glob("*") if p.name.isdecimal()}
        | {int(p.name.split("-")[0]) for p in leftovers}
    ) - {x.ordinal for x in active}
    if pending:
        for (i,) in pg.execute(
            "SELECT ordinal FROM radio.harvest_job WHERE plan=%s AND state='done' AND ordinal=ANY(%s::int[])",
            (plan, list(pending)),
        ):
            folder = spool / "marks" / str(i)
            if folder.exists():
                with (folder / "lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    shutil.rmtree(folder)
            for path in leftovers:
                if path.name.startswith(f"{i}-"):
                    if (path / "result/manifest.json").exists():
                        if active:
                            continue
                        target = Path(progress.read(path / "attempt.json")["target"])
                        bundles.quarantine(path, path / "result", target, cfg["result_floor_bytes"])
                    else:
                        shutil.rmtree(path)


def _public_slot(worker):
    if not isinstance(worker, dict) or worker.keys() != {
        "slot",
        "windows",
        "idle_seconds",
        "waiting_for_publication",
    }:
        return False
    return (
        type(worker["slot"]) is int
        and 1 <= worker["slot"] <= 64
        and type(worker["windows"]) is int
        and 0 <= worker["windows"] < 2**53
        and type(worker["idle_seconds"]) in (int, float)
        and 0 <= worker["idle_seconds"] < 2**53
        and type(worker["waiting_for_publication"]) is bool
    )


def local_progress(cfg, plan):
    """Read only recent, public slot samples from this node's private spool."""
    result = {"state": "unavailable", "age_seconds": None, "workers": []}
    path = Path(cfg["spool"]) / plan / "status.json"
    try:
        snapshot = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {**result, "state": "absent"}
    except OSError, ValueError:
        return result
    if not isinstance(snapshot, dict):
        return result
    stamp = snapshot.get("sampled_at")
    if type(stamp) not in (int, float) or not 0 < stamp < 2**53:
        return result
    age = time.time() - stamp
    if age < 0:
        return {**result, "state": "stale"}
    result["age_seconds"] = age
    # An old sample cannot establish current workers beyond a lease interval.
    if age >= cfg["lease_seconds"]:
        return {**result, "state": "stale"}
    workers = snapshot.get("workers")
    if isinstance(workers, list) and all(_public_slot(worker) for worker in workers):
        result.update(state="fresh", workers=workers)
    return result


def supervise(pg, cfg, plan, entries, spool, active, lock, restoring, takeover):
    """No database transaction spans decoding, transfer or waiting for a result."""
    node = cfg["node"]
    mode = leases.mode_of(pg, plan, node)
    renewed = leases.heartbeat(pg, plan, cfg, active)
    for lease, child in list(active.items()):
        root = child.root
        if (lease.ordinal, lease.attempt) not in renewed:
            reap(child)
            if not reconcile(pg, plan, cfg, root, lease):
                root.rename(root.with_suffix(".stale"))
            del active[lease]
            continue
        timeout = False
        stopping = mode == "stop"
        if child.proc.poll() is None:
            freeze(child, mode == "pause")
            timeout = (
                not child.paused
                and child.stalled(cfg)
                and not (root / "result/manifest.json").exists()
            )
            if not stopping and not timeout:
                continue
            reap(child)
        if not reconcile(pg, plan, cfg, root, lease):
            sealed = (root / "result/manifest.json").exists()
            error = None if timeout else progress.read(root / "error.json").get("error")
            if (
                not stopping
                and child.proc.returncode == -signal.SIGKILL
                and memory_kills() > child.oom
            ):
                error = "MemoryKill"
            crash = not stopping and not error
            if sealed and crash and leases.retry_publish(pg, plan, node, lease):
                active[lease] = start(root, child.slot, lock)
                continue
            leases.finish(
                pg,
                plan,
                node,
                lease.ordinal,
                lease.attempt,
                error=error,
                crash=crash,
                stopped=stopping,
            )
            root.rename(root.with_suffix(".interrupted"))
        del active[lease]
    if restoring and mode in ("resume", "drain"):
        restoring = not recovery(pg, plan, cfg, spool, lock, active)
    clean_marks(pg, plan, spool, active, cfg)
    stats = leases.counts(pg, plan)
    closing = (
        not active and not stats.get("running") and not stats.get("ready") and not stats.get("kept")
    )
    while not restoring and mode == "resume" and len(active) < cfg["workers"]:
        if shutil.disk_usage(spool).free <= cfg["floor_bytes"] + (1 + len(active)) * cfg.get(
            "reserve_bytes", 0
        ):
            break
        lease = leases.claim(pg, plan, cfg, active, takeover=takeover)
        if not lease:
            break
        slots = {child.slot for child in active.values()}
        slot = next(n for n in range(1, cfg["workers"] + 1) if n not in slots)
        root = setup(cfg, plan, entries[lease.ordinal - 1], lease, slot, spool)
        active[lease] = start(root, slot, lock)
    sampled_at = time.time()
    now = time.monotonic()
    workers = [child.snapshot(now) for child in sorted(active.values(), key=lambda c: c.slot)]
    stats.update(mode=mode, local_open=len(active), sampled_at=sampled_at, workers=workers)
    progress.write(spool / "status.json", stats)
    telemetry.update(
        files_done=stats.get("done", 0),
        files_open=len(active),
        files_waiting=len(entries) - stats.get("done", 0),
        paused=int(mode == "pause"),
        worker_idle={worker["slot"]: worker["idle_seconds"] for worker in workers},
    )
    return restoring, mode == "stop" or (
        not active and not restoring and (mode == "drain" or (mode == "resume" and closing))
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
    if cfg.get("reference_plan") and progress.read(spool / "reference.json").get(
        "answer"
    ) != bundles.sha(Path(cfg["reference_results"]) / "answers.json"):
        raise leases.PlanError("run reference-check before joining")
    connected = last = time.monotonic()
    with (spool / "node.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            while True:
                try:
                    if pg is None:
                        pg = connect(cfg)
                        connected = last = time.monotonic()
                        pg.execute("SET statement_timeout='10s'")
                        from .changeover import work_entries

                        entries = work_entries(pg, plan, entries)
                    pg.execute("SELECT 1")
                    now = time.monotonic()
                    if now - last >= cfg["lease_seconds"]:
                        connected = now
                    last = now
                    restoring, done = supervise(
                        pg,
                        cfg,
                        plan,
                        entries,
                        spool,
                        active,
                        lock,
                        restoring,
                        now - connected >= cfg["lease_seconds"],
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
                            **leases.metrics(pg, plan, cfg["node"]),
                            free_bytes=shutil.disk_usage(spool).free,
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


def audit(cfg, plan, entries, ordinal, pg, legacy=None):
    entry = entries[ordinal - 1]
    owner = None
    if legacy:
        source = Path(entry["metadata"])
        with bundles.immutable(legacy) as db:
            meta = recording.store.read_meta(source, sequential=True)
            [(rid,)] = db.execute(
                "SELECT recording FROM recording_identity WHERE location=?",
                (str(source.parent / meta.file),),
            )
        expected = bundles.audit_hash(legacy.parent, snapshot=legacy, recording=rid, source=source)
    else:
        found = pg.execute(
            """SELECT node,artifact,digest FROM radio.harvest_job
            WHERE plan=%s AND ordinal=%s AND state='done'""",
            (plan, ordinal),
        ).fetchone()
        if not found or not found[1] or found[0] == cfg["node"]:
            raise leases.PlanError("need a completed recording from another node")
        owner = leases.node_name(found[0])
        target = Path(cfg["results"]) / plan / str(ordinal) / str(found[1])
        bundles.verify(target, found[2])
        expected = bundles.audit_hash(target)
    if not leases.capacity(entry, {cfg["node"]: cfg}):
        raise leases.PlanError("incompatible recording")
    spool = Path(cfg["spool"]) / plan
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (spool / "node.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=spool) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if shutil.disk_usage(spool).free <= cfg["floor_bytes"] + cfg.get("reserve_bytes", 0):
            raise leases.PlanError("audit disk floor")
        folder = Path(tmp) / "result"
        progress.write(folder.parent / "input.jsonl", entry)
        with recording.prepare(cfg, entry, folder):
            recording.record(cfg, entry, folder, folder)
        if bundles.audit_hash(folder) != expected:
            if owner:
                with pg.transaction():
                    leases.control(pg, plan, owner, "drain")
                    leases.hold(pg, plan, owner, True)
                raise leases.PlanError(
                    f"recording audit mismatch: drained and held node {owner}; after investigation, "
                    f"use resume --node {owner} and allow-load --node {owner}"
                )
            raise leases.PlanError("recording audit mismatch")
        print("audit matched")


def node_argument(value):
    try:
        return leases.node_name(value)
    except leases.PlanError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def command(argv=None):
    actions = {
        "reference-build": "Publish reference answers from an idle node.",
        "reference-check": "Check reference answers and record the receipt needed to join.",
        "seed": "Validate node capacity and install a new plan paused.",
        "adopt": "Adopt completed work from a closed store and release kept rows.",
        "status": "Print JSON totals, controls, errors and node counts.",
        "run": "Recover and supervise work until stopped, drained or complete.",
        "pause": "Freeze children while renewing leases.",
        "resume": "Clear the control at the selected scope.",
        "drain": "Finish open jobs without claiming more, then exit.",
        "stop": "End children and reserve their unfinished jobs for the node.",
        "release": "Fence attempts and free stopped work from a dead node.",
        "retry": "Queue a failed recording again.",
        "reject": "Keep completed non-legacy results and queue replacements.",
        "hold-load": "Withhold future loads from a producer.",
        "allow-load": "Remove the load hold from a producer.",
        "audit": "Replay another node's result or compare a closed store offline.",
        "verify": "Check the digests of accepted results.",
        "load": "Load eligible results or import a closed clip store.",
        "conversations": "Rebuild call groups on the partial replica.",
        "finalise": "Check loaded totals, build hourly counts and regroup calls.",
    }
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="actions:\n" + "\n".join(f"  {name:<16} {help}" for name, help in actions.items()),
    )
    parser.add_argument("settings", type=Path, help="Path to the node settings JSON file.")
    parser.add_argument("action", choices=actions, metavar="ACTION", help="Action listed below.")
    parser.add_argument("--kept", type=Path, help="Plan and ordinals to reserve when seeding.")
    parser.add_argument("--all", action="store_true", help="Apply a control to the whole plan.")
    parser.add_argument("--legacy", type=Path, help="Path to a frozen legacy harvest database.")
    parser.add_argument("--ordinal", type=int, help="Select a recording by its one-based ordinal.")
    parser.add_argument("--node", type=node_argument, help="Select a node by its operator label.")
    parser.add_argument("--memory-mib", type=int, help="Set a new memory estimate for retry.")
    parser.add_argument("--clips", type=Path, help="Path to a closed single-machine clip store.")
    args = parser.parse_args(argv)
    if args.node and args.all:
        parser.error("--node conflicts with --all")
    if args.legacy and args.kept:
        parser.error("--legacy conflicts with --kept")
    if args.legacy and args.clips and args.action != "finalise":
        parser.error("--legacy conflicts with --clips")
    controls = ("pause", "resume", "drain", "stop")
    allowed = {
        "all": controls,
        "node": (*controls, "release", "retry", "reject", "hold-load", "allow-load"),
        "kept": ("seed",),
        "legacy": ("seed", "adopt", "audit", "verify", "load", "finalise"),
        "clips": ("load", "finalise"),
        "ordinal": ("load", "verify", "audit", "retry", "reject"),
        "memory_mib": ("retry",),
    }
    for name, actions in allowed.items():
        if (
            getattr(args, name) is not None
            and getattr(args, name) is not False
            and args.action not in actions
        ):
            parser.error(f"--{name.replace('_', '-')} is not supported for {args.action}")
    if args.ordinal is not None:
        if args.ordinal < 1:
            parser.error("--ordinal must be at least 1")
        if args.clips and args.action == "load":
            parser.error("--ordinal conflicts with --clips")
    cfg = settings(args.settings, reference=args.action in ("reference-build", "reference-check"))
    plan, entries = leases.read_plan(Path(cfg["plan"]), cfg["release"])
    nodes = cfg.get("nodes", {cfg["node"]: cfg})
    if args.action in ("reference-build", "reference-check"):
        spool = Path(cfg["spool"]) / plan
        spool.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (spool / "node.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.action == "reference-build":
                recording.references(cfg, build=True)
            else:
                (spool / "reference.json").unlink(missing_ok=True)
                digest = bundles.sha(Path(cfg["reference_results"]) / "answers.json")
                recording.references(cfg)
                progress.write(spool / "reference.json", {"answer": digest})
        print("reference success")
        return
    if args.action == "audit" and args.legacy:
        if not args.ordinal or not 1 <= args.ordinal <= len(entries):
            parser.error("provide --ordinal in the plan")
        audit(cfg, plan, entries, args.ordinal, None, args.legacy.absolute())
        return
    if args.action == "run":
        run(cfg, plan, entries)
        return
    with connect(cfg) as pg:
        from .changeover import guard

        guard(pg, plan, args.action)
        if args.action == "seed":
            prior = bundles.carry_over(args.legacy.absolute(), entries) if args.legacy else {}
            kept = ()
            if args.kept:
                data = json.loads(args.kept.read_bytes())
                kept = data["ordinals"]
                if data["plan"] != plan or len(set(kept)) != len(kept):
                    raise leases.PlanError("wrong kept list")
            leases.seed(pg, plan, entries, prior, nodes=nodes, kept=kept)
        elif args.action == "adopt":
            if not args.legacy:
                parser.error("provide the closed snapshot with --legacy")
            leases.adopt(pg, plan, bundles.carry_over(args.legacy.absolute(), entries))
        elif args.action == "audit":
            if not args.ordinal or not 1 <= args.ordinal <= len(entries):
                parser.error("provide --ordinal in the plan")
            audit(cfg, plan, entries, args.ordinal, pg)
        elif args.action in ("load", "verify"):
            from . import replica

            if args.clips and args.action == "load":
                replica.clips(pg, plan, args.clips.absolute())
            else:
                replica.consume(pg, cfg, plan, args.legacy, args.action == "load", args.ordinal)
        elif args.action in ("conversations", "finalise"):
            from . import replica

            if args.action == "finalise":
                replica.compare(pg, cfg, plan, args.legacy, args.clips)
            replica.refresh(pg, plan, final=args.action == "finalise")
        elif args.action == "release":
            if not args.node:
                parser.error("name the dead node with --node")
            print("released", leases.release(pg, plan, args.node))
        elif args.action == "reject":
            print("rejected", leases.reject(pg, plan, args.node, args.ordinal))
        elif args.action in ("hold-load", "allow-load"):
            leases.hold(pg, plan, args.node or cfg["node"], args.action == "hold-load")
        elif args.action == "retry":
            leases.retry(pg, plan, args.ordinal, nodes, node=args.node, memory=args.memory_mib)
        elif args.action != "status":
            leases.control(pg, plan, "" if args.all else args.node or cfg["node"], args.action)
        stats = leases.counts(pg, plan)
        stats.update(mode=leases.mode_of(pg, plan, cfg["node"]), plan=plan, total=len(entries))
        if args.action == "status":
            stats["errors"] = list(
                pg.execute(
                    "SELECT ordinal,error,load_error FROM radio.harvest_job WHERE plan=%s AND (error IS NOT NULL OR load_error IS NOT NULL)",
                    (plan,),
                )
            )
            stats["controls"] = list(
                pg.execute(
                    "SELECT node,mode,hold_load FROM radio.harvest_control WHERE plan=%s", (plan,)
                )
            )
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
            stats["local_progress"] = local_progress(cfg, plan)
        print(json.dumps(stats))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        command()
    except leases.PlanError as error:
        sys.exit(str(error))
    except Exception as error:  # noqa: BLE001 - database errors can include private rows
        sys.exit("Cluster command failed: " + type(error).__name__)
