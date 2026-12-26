"""Release changes on generated recordings only."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from airsweeper import harvest
from airsweeper.harvest import bundles, recording
from tests.test_harvest_cluster import example


def inventory(tmp_path, release, package, tools):
    versions = tmp_path / f"tools-{release}"
    versions.write_text(json.dumps(tools))
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "airsweeper.harvest.move",
            "inventory",
            release,
            str(package),
            str(versions),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_move_inventory(tmp_path):
    package = tmp_path / "package"
    shutil.copytree(
        Path(harvest.__file__).parents[1], package, ignore=shutil.ignore_patterns("__pycache__")
    )
    sensor = "packet-sensor-rtl433"
    tools = {
        "runtime": {"python": "synthetic"},
        "readers": {sensor: {"rtl_433": "one"}, "observe": {}},
    }
    policy = package / "data/rtl_433.toml"
    policy.write_text("fictional = 7\n")
    old = inventory(tmp_path, "old", package, tools)
    policy.write_text("fictional = 8\n")
    new = inventory(tmp_path, "new", package, tools)
    from airsweeper.harvest.move import differences

    assert differences(old, new, sensor) == ["data/rtl_433.toml"]
    assert differences(old, new, "observe") == []
    assert differences(old, new, "listen-am")
    tools["readers"][sensor]["rtl_433"] = "two"
    changed = inventory(tmp_path, "third", package, tools)
    assert differences(new, changed, sensor) == ["tool:rtl_433"]
    assert differences(new, changed, "observe") == []


def test_move_overlap_and_disappearance(tmp_path):
    from airsweeper.harvest.move import decide

    row = example(tmp_path, 2)
    row["channels"][0] = "200000000:15000:metadata-dab"
    folder = tmp_path / "sealed"
    recording.record({"release": "old"}, row, folder, folder)
    digest = bundles.sha(folder / "manifest.json")
    tools = {
        "runtime": {"python": "synthetic"},
        "readers": {"metadata-dab": {}, "observe": {}},
    }
    package = Path(harvest.__file__).parents[1]
    old = inventory(tmp_path, "old", package, tools)
    new = inventory(tmp_path, "new", package, tools)
    options = {"rerun": {"observe"}, "keep": {}}
    with bundles.immutable(folder / "harvest.db") as db:
        decision = decide(row, db, old, new, **options)
        assert decision["dependencies"] == ["metadata-dab"]
        assert decision["readers"]["observe"]["action"] == "rerun"
        Path(row["metadata"]).unlink()
        gone = decide(row, db, old, new, **options)
        for name in ("observe", "metadata-dab"):
            assert gone["readers"][name] == {"action": "unavailable", "reason": "missing original"}
    bundles.verify(folder, digest)
