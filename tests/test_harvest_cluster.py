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
                    "nodes": {n: {"budget_mib": 1024, "threads": 2} for n in ("left", "right")},
                    "lease_seconds": 8,
                }
            )
        )
        commands.append([sys.executable, "-m", "airsweeper.harvest.cluster", str(cfg), "run"])

    def act(*args):
        cluster.command([str(tmp_path / "left"), *args])

    key, _ = leases.read_plan(plan, "test")
    held = tmp_path / "kept"
    held.write_text(json.dumps({"plan": key, "ordinals": [1, 2, 3]}))
    act("seed", "--kept", str(held))
    assert leases.counts(pg, key) == {"kept": 3, "ready": 1, "loaded": 0}
    act("adopt", "--legacy", str(legacy))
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
    act("conversations")
    act("hold-load", "--node", "right")
    damaged = results / key / "3/1/manifest.json"
    restore = damaged.read_bytes()
    damaged.write_text("{}")
    act("load", "--legacy", str(legacy))
    assert pg.execute(
        "SELECT ordinal,load_error FROM radio.harvest_job WHERE loaded IS NULL ORDER BY ordinal"
    ).fetchall() == [(3, "ValueError"), (4, None)]
    damaged.write_bytes(restore)
    act("allow-load", "--node", "right")
    act("load", "--legacy", str(legacy))
    all_rows = pg.execute("SELECT id,uid FROM radio.event ORDER BY id").fetchall()
    assert all_rows[: len(first)] == first
    assert pg.execute("SELECT count(distinct recording_id) FROM radio.event").fetchone() == (4,)
    act("load", "--legacy", str(legacy))
    assert pg.execute("SELECT id,uid FROM radio.event ORDER BY id").fetchall() == all_rows
    assert leases.counts(pg, key) == {"done": 4, "loaded": 4}
    act("conversations")
    assert pg.execute("SELECT count(*) FROM radio.conversation_members").fetchone() == (4,)

    assert pg.execute("SELECT count(*) FROM radio.event WHERE kind='signal'").fetchone() == (0,)
    assert not pg.execute("SELECT 1 FROM radio.activity_hour").fetchone()
    old_path = results / key / "3/1"
    old_id = pg.execute(
        "SELECT event_id FROM radio.call WHERE mp3 LIKE %s", (str(old_path) + "/%",)
    ).fetchone()[0]
    pg.execute(
        """INSERT INTO radio.document(event_id,part,t,freq_hz,protocol_id,text,text_hash)
        SELECT id,'transcript',t,freq_hz,protocol_id,'synthetic',uid FROM radio.event WHERE id=%s""",
        (old_id,),
    )
    act("reject", "--ordinal", "3")
    assert leases.counts(pg, key)["ready"] == 1
    subprocess.run(commands[0], env=env, check=True, timeout=30)
    act("load", "--legacy", str(legacy))
    assert old_path.exists()
    assert not pg.execute("SELECT 1 FROM radio.event WHERE id=%s", (old_id,)).fetchone()
    assert pg.execute(
        """SELECT text FROM radio.document JOIN radio.call USING(event_id) WHERE mp3 LIKE %s""",
        (str(results / key / "3/2") + "/%",),
    ).fetchall() == [("synthetic",)]
    clips = tmp_path / "clips"
    extra = example(tmp_path, 7)
    assert harvest.run(
        clips, [Path(extra["metadata"])], extra["channels"], 1, 0, False, False, retain=True
    )
    act("load", "--clips", str(clips / "harvest.db"))
    act("load", "--clips", str(clips / "harvest.db"))
    act("finalise", "--legacy", str(legacy), "--clips", str(clips / "harvest.db"))
    assert pg.execute("SELECT sum(events) FROM radio.activity_hour").fetchone()[0] == 5


def test_single_machine_imports_without_driver():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
sys.modules["psycopg"]=None
from airsweeper.harvest import stream,service
for name in ('cluster','leases','recording','bundles','replica'):
    assert 'airsweeper.harvest.'+name not in sys.modules
""",
        ],
        check=True,
        timeout=20,
    )


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires the real MP3 encoder")
def test_join_progress_and_private_copy(tmp_path, monkeypatch):
    import sqlite3

    from airsweeper.harvest import progress

    row = example(tmp_path, 6)
    plan = tmp_path / "plan"
    progress.write(plan, row)
    shared = tmp_path / "shared"
    shared.mkdir()
    settings = tmp_path / "node.json"
    cfg: dict = {
        "node": "worker",
        "spool": str(tmp_path / "spool"),
        "results": str(shared),
        "plan": str(plan),
        "release": "synthetic",
        "dsn_file": str(tmp_path / "unused"),
        "workers": 1,
        "threads": 1,
        "budget_mib": 1024,
        "copy_slots": 1,
        "floor_bytes": 0,
        "result_floor_bytes": 0,
        "lease_seconds": 9,
        "reference_plan": str(plan),
        "reference_results": str(shared / "answers"),
    }
    progress.write(settings, cfg)
    monkeypatch.setattr(os, "environ", os.environ.copy())
    cluster.command([str(settings), "reference-build"])
    cluster.command([str(settings), "reference-check"])
    key, entries = leases.read_plan(plan, cfg["release"])
    spool = Path(cfg["spool"]) / key
    saved = None
    for n in (1, 2):
        job = cluster.setup(cfg, key, entries[0], leases.Lease(1, n, 512, 1), 1, spool)
        recording.execute(job)
        journal = next((spool / "marks/1/result/.unfinished").rglob("windows.db"))
        if saved is not None:
            assert journal.stat().st_ino == saved
        saved = journal.stat().st_ino
        target = shared / key / "1" / str(n)
        assert bundles.audit_hash(target) == bundles.audit_hash(shared / "answers" / "1")
        digest = progress.read(job / "receipt.json")["digest"]
        with bundles.private_copy(target, digest, spool) as local:
            assert local.stat().st_mode & 0o777 == 0o600
            assert local.parent.stat().st_mode & 0o777 == 0o700
            assert bundles.sha(local) == bundles.sha(target / "harvest.db")
    folder = job / "result"
    with pytest.raises(OSError, match="floor"), bundles.private_copy(target, digest, spool, 10**24):
        pytest.fail("ignored disk floor")
    with sqlite3.connect(folder / "harvest.db") as db:
        db.execute("UPDATE calls SET encrypted=0,status='unknown'")
    db.close()
    bundles.seal(folder)
    with sqlite3.connect(folder / "harvest.db") as db:
        db.execute("UPDATE calls SET mp3=NULL,encrypted=1")
    db.close()
    bundles.seal(folder)
    with sqlite3.connect(folder / "harvest.db") as db:
        db.execute("UPDATE calls SET encrypted=0,status='unknown',mp3='missing.mp3'")
    db.close()
    with pytest.raises(FileNotFoundError):
        bundles.seal(folder)
    (target / "manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="manifest"), bundles.private_copy(target, digest, spool):
        pytest.fail("bad manifest admitted")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires the real MP3 encoder")
def test_reference_failure_keeps_private_result(tmp_path):
    from airsweeper.harvest import progress

    plan = tmp_path / "plan"
    progress.write(plan, example(tmp_path, 6))
    shared = tmp_path / "shared"
    shared.mkdir()
    settings = tmp_path / "node.json"
    spool = tmp_path / "spool"
    answers = shared / "answers"
    progress.write(
        settings,
        {
            "node": "worker",
            "spool": str(spool),
            "results": str(shared),
            "plan": str(plan),
            "release": "synthetic",
            "dsn_file": str(tmp_path / "unused"),
            "workers": 1,
            "threads": 1,
            "budget_mib": 1024,
            "copy_slots": 1,
            "floor_bytes": 0,
            "result_floor_bytes": 0,
            "lease_seconds": 9,
            "reference_plan": str(plan),
            "reference_results": str(answers),
        },
    )
    cmd = [sys.executable, "-m", "airsweeper.harvest.cluster", str(settings)]
    subprocess.run([*cmd, "reference-build"], check=True)
    subprocess.run([*cmd, "reference-check"], check=True)
    receipt = next(spool.glob("*/reference.json"))
    # Make the expected digest describe different audio.
    next((answers / "1/audio").glob("*.mp3")).write_bytes(b"private placeholder")
    index = progress.read(answers / "answers.json")
    index["digests"] = [bundles.audit_hash(answers / "1")]
    progress.write(answers / "answers.json", index)
    failed = subprocess.run([*cmd, "reference-check"], check=False, capture_output=True, text=True)
    assert failed.returncode
    assert failed.stderr.strip() == "reference 1 calls audio"
    assert not receipt.exists()
    [kept] = spool.glob("reference-1-*/result")
    assert kept.parent.stat().st_mode & 0o777 == 0o700
    assert (kept / "harvest.db").is_file()
    assert next((kept / "audio").glob("*.mp3")).stat().st_size > 100

    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(kept / "harvest.db")) as db:
        db.execute("UPDATE work SET state='pending'")
        db.commit()
    assert bundles.difference(answers / "1", kept) == "work row"
    with closing(sqlite3.connect(kept / "harvest.db")) as db:
        db.execute("DELETE FROM work")
        db.commit()
    assert bundles.difference(answers / "1", kept) == "work count"


def test_worker_error_keeps_location_and_only_safe_message(tmp_path):
    from airsweeper.harvest import progress

    job = tmp_path / "private"
    job.mkdir()
    progress.write(
        job / "attempt.json",
        {
            "settings": {"copy_slots": 1, "node": "test"},
            "slot": 1,
            "lease": {"ordinal": 1},
            "target": "unused",
        },
    )
    progress.write(job / "input.jsonl", {"metadata": "unused", "channels": ["private-payload"]})
    result = subprocess.run(
        [sys.executable, "-m", "airsweeper.harvest.recording", str(job)],
        env={**os.environ, "OTEL_SDK_DISABLED": "true"},
        timeout=30,
        check=False,
    )
    assert result.returncode == 1
    report = progress.read(job / "error.json")
    assert report["error"] == "ValueError"
    assert report["message"] == "expected HZ:WIDTH:DETECTOR"
    assert "__init__.py:" in report["traceback"]
    assert " in parse" in report["traceback"]
    assert "private" not in json.dumps(recording.failure_report(ValueError("private-payload")))
    assert "private" not in json.dumps(report)


def test_recording_preserves_scan_failure(tmp_path, monkeypatch):
    import errno

    from airsweeper.harvest import decode

    def exhausted(*args, **kwargs):
        raise OSError(errno.EMFILE, "private-payload", "private-file")

    monkeypatch.setattr(decode, "source", exhausted)
    with pytest.raises(OSError) as caught:
        recording.record(
            {"release": "synthetic"},
            example(tmp_path, 9),
            tmp_path / "result",
            tmp_path / "target",
            journal=tmp_path / "journal",
        )
    report = recording.failure_report(caught.value)
    assert report["message"] == os.strerror(errno.EMFILE)
    assert " in exhausted" in report["traceback"]
    assert "private" not in json.dumps(report)
