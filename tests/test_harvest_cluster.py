"""Exercise sealed results over synthetic audio, with optional disposable search tests."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from airsweeper import harvest
from airsweeper.harvest import bundles, cluster, leases, recording
from airsweeper.synth import analogue
from airsweeper.synth.scene import mix, write_scene

pytest_plugins = ["tests.test_listen_search"]


def example(tmp_path, n):
    rng = np.random.default_rng(n)
    name = f"input{n}"
    iq = analogue.am(rng, 2) + mix([], 0, 48000, 2, rng, noise_rms=0.05)
    write_scene(tmp_path, name, iq, 200000000, 48000)
    return {
        "metadata": str(tmp_path / (name + ".sigmf-meta")),
        "channels": ["200000000:15000:listen-am", "200000000:15000:observe"],
        "memory_mib": 512,
    }


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires the real MP3 encoder")
def test_single_recording_parity(tmp_path):
    row = example(tmp_path, 2)
    old = tmp_path / "old"
    source = Path(row["metadata"])
    assert harvest.run(old, [source], row["channels"], 1, 0, False, False, retain=True)
    assert bundles.carry_over(old / "harvest.db", [row]) == {
        1: (bundles.sha(old / "harvest.db"), 1)
    }
    with pytest.raises(ValueError, match="partial"):
        bundles.carry_over(old / "harvest.db", [{**row, "channels": row["channels"][:1]}])
    folder = tmp_path / "local"
    target = tmp_path / "plan" / "1" / "1"
    recording.record({"release": "example"}, row, folder, target)
    with pytest.raises(OSError, match="floor"):
        bundles.publish(folder, target, 10**24)
    assert not target.exists()
    digest = bundles.publish(folder, target, 0)
    assert bundles.publish(folder, target, 0) == digest
    assert bundles.audit_hash(old) == bundles.audit_hash(target)
    with bundles.immutable(target / "harvest.db") as db:
        [(audio,)] = db.execute("SELECT mp3 FROM calls")
        assert Path(audio).parent == target / "audio"
        assert Path(audio).read_bytes() == next((old / "audio").glob("*.mp3")).read_bytes()
    Path(audio).write_bytes(b"damaged")
    with pytest.raises(ValueError, match="digest"):
        bundles.verify(target, digest)


def test_cluster_replay(postgres, tmp_path):
    pg, dsn = postgres
    inputs = [example(tmp_path, i) for i in (2, 3, 4, 5)]
    original = tmp_path / "original"
    assert harvest.run(
        original,
        [Path(r["metadata"]) for r in inputs[:2]],
        inputs[0]["channels"],
        1,
        0,
        False,
        False,
        retain=True,
    )
    legacy = original / "harvest.db"
    inputs[2]["only_node"] = "left"
    inputs[3]["only_node"] = "right"
    plan = tmp_path / "plan"
    plan.write_text("".join(json.dumps(r) + "\n" for r in inputs))
    results = tmp_path / "finished"
    results.mkdir()
    commands = []
    for node in ("left", "right"):
        cfg = tmp_path / node
        cfg.write_text(
            json.dumps(
                {
                    "node": node,
                    "plan": str(plan),
                    "release": "test",
                    "dsn_file": str(dsn),
                    "spool": str(tmp_path / (node + "-jobs")),
                    "results": str(results),
                    "workers": 1,
                    "threads": 2,
                    "budget_mib": 1024,
                    "copy_slots": 1,
                    "floor_bytes": 0,
                    "result_floor_bytes": 0,
                    "gpu": False,
                    "lease_seconds": 8,
                }
            )
        )
        commands.append([sys.executable, "-m", "airsweeper.harvest.cluster", str(cfg), "run"])

    def act(*args):
        cluster.command([str(tmp_path / "left"), *args])

    act("seed", "--legacy", str(legacy))
    key, _ = leases.read_plan(plan, "test")
    assert leases.counts(pg, key) == {"done": 2, "ready": 2, "loaded": 0}
    act("resume", "--all")
    env = {**os.environ, "OTEL_SDK_DISABLED": "true"}
    with subprocess.Popen(commands[0], env=env) as a, subprocess.Popen(commands[1], env=env) as b:
        try:
            assert a.wait(timeout=35) == b.wait(timeout=35) == 0
        finally:
            for proc in (a, b):
                if proc.poll() is None:
                    proc.kill()
    assert pg.execute("SELECT node,attempt FROM radio.harvest_job ORDER BY ordinal").fetchall() == [
        (None, 0),
        (None, 0),
        ("left", 1),
        ("right", 1),
    ]
    act("verify", "--legacy", str(legacy))
    act("load", "--legacy", str(legacy), "--ordinal", "1")
    first = pg.execute("SELECT id,uid FROM radio.event ORDER BY id").fetchall()
    assert first and pg.execute("SELECT count(*) FROM radio.recording").fetchone() == (1,)
    act("load", "--legacy", str(legacy))
    all_rows = pg.execute("SELECT id,uid FROM radio.event ORDER BY id").fetchall()
    assert all_rows[: len(first)] == first
    assert pg.execute("SELECT count(distinct recording_id) FROM radio.event").fetchone() == (4,)
    act("load", "--legacy", str(legacy))
    assert pg.execute("SELECT id,uid FROM radio.event ORDER BY id").fetchall() == all_rows
    assert leases.counts(pg, key) == {"done": 4, "loaded": 4}
    act("conversations")
    assert pg.execute("SELECT count(*) FROM radio.conversation_members").fetchone() == (4,)
