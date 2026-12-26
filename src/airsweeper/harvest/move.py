"""Plan a shared harvest release change without modifying accepted recordings."""

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

from airsweeper.listen_devices import FLDIGI
from airsweeper.listen_sondes import PROGRAMS
from airsweeper.sigmf import RecordingError

from . import bundles, changeover, cluster, decode, leases, parse, store


def inventory(release, package, tools):
    """Read a provisioned package as data. Never import the old reader code."""
    files = {}
    for path in sorted(package.rglob("*")):
        key = path.relative_to(package)
        if path.is_symlink():
            raise ValueError("unexpected link in release")
        if path.is_file() and "__pycache__" not in key.parts and path.suffix != ".pyc":
            files[key.as_posix()] = bundles.sha(path)
    result = {"format": 1, "release": release, "files": files, "tools": tools}
    validate(result, release)
    return result


def validate(data, release):
    if not release or data["release"] != release or data["format"] != 1:
        raise ValueError("wrong release inventory")
    files = data["files"]
    if not {"harvest/decode.py", "harvest/store.py", "harvest/events.py"} <= files.keys():
        raise ValueError("incomplete release")
    if any(len(value) != 64 or len(bytes.fromhex(value)) != 32 for value in files.values()):
        raise ValueError("invalid release digest")
    versions = data["tools"]
    if not isinstance(versions["readers"], dict):
        raise TypeError("expected reader tool lists")
    for group in [versions["runtime"], *versions["readers"].values()]:
        if not isinstance(group, dict) or not all(
            name and isinstance(value, str) and value.strip() for name, value in group.items()
        ):
            raise ValueError("invalid tool version")


def _required_tools(name):
    """Minimum evidence for the external programs dispatched by the current readers."""
    if name in {
        decode.SENSOR,
        "sensors",
        "packet-tyre-rtl433",
        "packet-toyota-tpms",
        "packet-eurochron",
        "packet-x3d",
    }:
        return {"rtl_433"}
    if name == "packet-flex":
        return {"multimon-ng"}
    if name.startswith("packet-"):
        mode = name[7:]
        if mode in PROGRAMS:
            return {PROGRAMS[mode][0]}
        if decode.MODULES.get(mode) == "listen_space":
            if mode == "iridium":
                return {"iridium-extractor", "iridium-parser.py"}
            return {"gr_satellites"} if mode == "sat-telemetry" else {"satdump"}
    if name.startswith("listen-"):
        mode = name[7:]
        if mode in decode.amateur.CALLS:
            return {"ffmpeg"}
        if mode in FLDIGI:
            return {"fldigi-benchmark"}
        if mode.startswith("js8"):
            return {"js8", "js8py"}
        if mode in decode.amateur.PERIOD:
            return {"wsprd" if mode == "wspr" else "jt9"}
        if mode.startswith("datv-"):
            return {"leandvb", "ffmpeg"}
        if mode.startswith("packet-"):
            return {"atest"}
        if mode == "ardop":
            return {"ardopcf"}
    detector = decode.registry().get(name)
    return set(detector.needs) if detector else set()


def differences(old, new, name):
    """Require positive evidence, including an explicit empty tool list for pure readers."""
    reasons = set()
    required = _required_tools(name)
    for item in (old, new):
        tools = item["tools"]
        if not tools["runtime"] or name not in tools["readers"]:
            reasons.add("unknown runtime or reader tools")
        versions = tools["readers"].get(name, {})
        reasons.update(f"missing {program} version" for program in required - versions.keys())
        if name.startswith("listen-") and name[7:] in decode.amateur.CALLS - decode.events.ANALOGUE:
            # The deployed worker, not the inventory host, chooses the available DSD binary.
            alternatives = {"dsd-fme"}
            if name != "listen-m17":
                alternatives.add("dsd-fme-neo")
            if name == "listen-ysf":
                alternatives.add("dsd-neo")
            if not alternatives.intersection(versions):
                reasons.add("missing DSD version")
        if "rtl_433" in required:
            for path in ("data/rtl_433.toml", "listen_sensors.py", "detectors/sensors.py"):
                if path not in item["files"]:
                    reasons.add("missing " + path)
    for key in old["files"].keys() | new["files"].keys():
        # The sensor policy is not used by the observation or analogue AM path.
        # Unclassified module changes deliberately invalidate every reader.
        if key in {
            "harvest/move.py",
            "harvest/changeover.py",
            "harvest/move_schema.py",
            "harvest/overlay.py",
            "listen_shared.py",
            "listen_search.py",
        }:
            continue
        if key == "data/rtl_433.toml" and name in {"observe", "listen-am"}:
            continue
        if old["files"].get(key) != new["files"].get(key):
            reasons.add(key)
    for prefix, a, b in (
        ("runtime:", old["tools"]["runtime"], new["tools"]["runtime"]),
        ("tool:", old["tools"]["readers"].get(name, {}), new["tools"]["readers"].get(name, {})),
    ):
        reasons.update(prefix + key for key in a.keys() | b.keys() if a.get(key) != b.get(key))
    return sorted(reasons)


def _dependencies(requests, selected):
    """Close overlapping passbands transitively, including other tunes of a reader."""
    required = set(selected)
    while True:
        before = required.copy()
        for left in requests:
            if left.decoder in before:
                a = left.tuning
                for right in requests:
                    b = right.tuning
                    if 2 * abs(a.centre - b.centre) < a.width + b.width:
                        required.add(right.decoder)
        if required == before:
            return sorted(required - selected)


def _work(db, path, request):
    key = store.key(path, request)
    work = db.execute(
        "SELECT version,settings,state FROM work WHERE path=? AND hz=? AND width=? AND decoder=?",
        key,
    ).fetchone()
    if not work or work[2] != "done":
        return "missing completed work"
    settings = json.loads(work[1])
    build = decode.build(request.decoder)
    if work[0] != request.version or settings.get("build") != build:
        return "reader version or build changed"
    if settings.get("admission_reason") != request.reason:
        return "admission changed"
    intervals = db.execute(
        """SELECT w.version,w.build,w.state,w.first,w.stop,w.digest,json_extract(i.cut,'$.name')
           FROM interval_work w LEFT JOIN intervals i ON (i.path,i.hz,i.width,i.sample_offset)=(w.path,w.hz,w.width,w.first)
           WHERE w.path=? AND w.hz=? AND w.width=? AND w.decoder=?""",
        key,
    ).fetchall()
    if not intervals or any(
        version != request.version
        or prior != build
        or state not in {"found", "empty", "skipped", "rejected"}
        or first >= stop
        or (digest is not None and digest != cut)
        for version, prior, state, first, stop, digest, cut in intervals
    ):
        return "missing or inconsistent interval evidence"
    return None


def decide(entry, db, old, new, *, rerun, keep, legacy=False, arithmetic=None):
    """Classify every covered reader, never treating an operator override as proof."""
    path = Path(entry["metadata"])
    requests = parse(entry["channels"])
    try:
        meta = store.read_meta(path, sequential=True)
        if entry.get("timing") == "parent-only":
            meta = replace(meta, start=entry["parent_start"])
        stamp = store.input_stamp(path, meta)
    except (FileNotFoundError, RecordingError) as exc:
        missing = isinstance(exc, FileNotFoundError) or isinstance(exc.__cause__, FileNotFoundError)
        reason = "missing original" if missing else "unusable original"
        return {
            "dependencies": [],
            "readers": {r.decoder: {"action": "unavailable", "reason": reason} for r in requests},
        }
    requests = tuple(r for r in requests if r.tuning.covered(meta))
    if not requests:
        raise ValueError("no covered readers")
    if db is not None:
        prior = db.execute("SELECT stamp FROM indexed_input WHERE path=?", (str(path),)).fetchone()
        if not prior or prior[0] != stamp:
            raise ValueError("original recording identity changed")
    readers = {}
    for name in sorted({r.decoder for r in requests}):
        reasons = differences(old, new, name)
        if db is None:
            reasons = ["unfinished"]
        elif legacy:
            reasons.append("legacy snapshot, not individually sealed")
        else:
            if arithmetic is not None and arithmetic != bundles.arithmetic():
                reasons.append("arithmetic changed")
            reasons.extend(
                sorted(
                    {
                        reason
                        for r in requests
                        if r.decoder == name and (reason := _work(db, path, r))
                    }
                )
            )
        if name in rerun:
            reasons.append("requested")
        action = "rerun" if reasons else "adopt"
        if db is not None and reasons and name in keep and name not in rerun:
            action = "kept, not proved"
            reasons.append(keep[name])
        readers[name] = {"action": action, "reason": "; ".join(reasons) or "matching evidence"}
    selected = {name for name, item in readers.items() if item["action"] == "rerun"}
    dependencies = _dependencies(requests, selected)
    for name in dependencies:
        readers[name] = {"action": "rerun", "reason": "overlapping passband"}
    return {
        "readers": readers,
        "dependencies": dependencies,
        "input_digest": hashlib.sha256(stamp.encode()).hexdigest(),
        "requests": [[r.tuning.centre, r.tuning.width, r.decoder] for r in requests],
    }


def summary(entries, decisions):
    counts = Counter()
    totals = {"fetch_bytes": 0, "cost": 0, "unknown_fetch_bytes": 0, "unknown_cost": 0}
    for entry, decision in zip(entries, decisions, strict=True):
        actions = [r["action"] for r in decision["readers"].values()]
        counts.update(actions)
        if "rerun" in actions:
            for key in ("fetch_bytes", "cost"):
                if key in entry:
                    totals[key] += entry[key]
                else:
                    totals["unknown_" + key] += 1
    return {"counts": dict(counts), **totals}


def inspect_plan(pg, cfg, entries, old, new, args):
    plan, previous = leases.read_plan(Path(cfg["plan"]), old["release"])
    if entries != previous:
        raise ValueError("different input plan")
    rows = pg.execute(
        """SELECT ordinal,state,digest,artifact,legacy_id,loaded IS NOT NULL
           FROM radio.harvest_job WHERE plan=%s ORDER BY ordinal""",
        (plan,),
    ).fetchall()
    if [r[0] for r in rows] != list(range(1, len(entries) + 1)):
        raise ValueError("incomplete source queue")
    selected = set(args.ordinal or range(1, len(entries) + 1))
    if selected - set(range(1, len(entries) + 1)):
        raise ValueError("unknown ordinal")
    keep = dict(args.keep or ())
    if any(not reason.strip() for reason in keep.values()):
        raise ValueError("keep needs a reason")
    known = {r.decoder for i in selected for r in parse(entries[i - 1]["channels"])}
    if (set(args.rerun) | keep.keys()) - known:
        raise ValueError("unknown selected reader")
    decisions = []
    snapshot = None
    for (i, state, digest, artifact, legacy, loaded), entry in zip(rows, entries, strict=True):
        options = {
            "rerun": set(args.rerun) if i in selected else set(),
            "keep": keep if i in selected else {},
        }
        if state == "done":
            if legacy is not None:
                if not args.legacy:
                    raise ValueError("provide frozen legacy store")
                source = args.legacy.absolute()
                snapshot = snapshot or bundles.sha(source)
                if digest != snapshot:
                    raise ValueError("legacy store changed")
                arithmetic = None
            else:
                folder = Path(cfg["results"]) / plan / str(i) / str(artifact)
                bundles.verify(folder, digest)
                source = folder / "harvest.db"
                arithmetic = json.loads((folder / "manifest.json").read_bytes())["arithmetic"]
            with bundles.immutable(source) as db:
                if legacy is not None:
                    location = db.execute(
                        "SELECT location FROM recording_identity WHERE recording=?", (legacy,)
                    ).fetchone()
                    stamp = db.execute(
                        "SELECT stamp FROM indexed_input WHERE path=?", (entry["metadata"],)
                    ).fetchone()
                    if not stamp or location != (
                        str(Path(entry["metadata"]).parent / json.loads(stamp[0])[1]),
                    ):
                        raise leases.PlanError(f"legacy recording mismatch at ordinal {i}")
                decision = decide(
                    entry, db, old, new, legacy=legacy is not None, arithmetic=arithmetic, **options
                )
        else:
            decision = decide(entry, None, old, new, **options)
        decisions.append(
            {
                "ordinal": i,
                "prior": state,
                "loaded": loaded,
                "legacy": legacy is not None,
                **decision,
            }
        )
    return {"previous": plan, "recordings": decisions, **summary(entries, decisions)}


def command(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    build = actions.add_parser("inventory")
    build.add_argument("release")
    build.add_argument("package", type=Path)
    build.add_argument("tools", type=Path)
    for name in ("accept", "revert", "index"):
        action = actions.add_parser(name)
        action.add_argument("settings", type=Path)
        if name != "index":
            action.add_argument("--legacy", type=Path)
    preview = argparse.ArgumentParser(add_help=False)
    preview.add_argument("settings", type=Path)
    preview.add_argument("old", type=Path)
    preview.add_argument("new", type=Path)
    preview.add_argument("--ordinal", type=int, action="append")
    preview.add_argument("--rerun", action="append", default=[])
    preview.add_argument("--keep", nargs=2, action="append", metavar=("READER", "REASON"))
    preview.add_argument("--legacy", type=Path)
    actions.add_parser("dry-run", parents=[preview])
    stage = actions.add_parser("stage", parents=[preview])
    stage.add_argument("--expand", action="store_true")
    args = parser.parse_args(argv)
    if args.action == "inventory":
        result = inventory(args.release, args.package, json.loads(args.tools.read_bytes()))
    elif args.action in {"accept", "revert", "index"}:
        cfg = cluster.settings(args.settings)
        plan, entries = leases.read_plan(Path(cfg["plan"]), cfg["release"])
        with cluster.connect(cfg) as pg:
            if args.action != "index":
                changeover.switch(
                    pg, cfg, plan, entries, args.legacy, revert=args.action == "revert"
                )
                return
            with pg.transaction():
                pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                result = changeover.index(pg, plan)
    else:
        cfg = cluster.settings(args.settings)
        old, new = (json.loads(path.read_bytes()) for path in (args.old, args.new))
        validate(old, old["release"])
        validate(new, cfg["release"])
        if old["release"] == new["release"]:
            raise ValueError("expected different releases")
        if new != inventory(cfg["release"], Path(__file__).parents[1], new["tools"]):
            raise ValueError("target inventory does not match installed package")
        plan, entries = leases.read_plan(Path(cfg["plan"]), cfg["release"])
        with cluster.connect(cfg) as pg, pg.transaction():
            if args.action == "stage":
                pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                pg.execute("SELECT pg_advisory_xact_lock(119323301)")
            else:
                pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            result = inspect_plan(pg, cfg, entries, old, new, args)
            result["plan"] = plan
            if args.action == "stage":
                changeover.stage(pg, cfg, entries, result, [old, new], args.expand)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        command()
    except leases.PlanError as error:
        sys.exit(str(error))
    except Exception as error:  # noqa: BLE001 - keep paths and database rows off the terminal
        sys.exit("Release move failed: " + type(error).__name__)
