"""An empty sensor result needs the same evidence as a successful one."""

import json
import subprocess
from pathlib import Path

from airsweeper import harvest, listen_sensors, listen_store
from airsweeper.detectors import sensors
from airsweeper.harvest import bundles, decode, move, overlay, recording
from tests.test_harvest_cluster import example


def test_empty_sensor_policy(tmp_path, monkeypatch):
    entry = example(tmp_path, 4)
    entry["channels"] = ["200000000:12000:packet-sensor-rtl433", "200015000:6000:observe"]
    sensor = "packet-sensor-rtl433"
    versions = {
        "runtime": {"python": "synthetic"},
        "readers": {sensor: {"rtl_433": "one"}, "observe": {}},
    }
    package = Path(harvest.__file__).parents[1]
    old = move.inventory("old", package, versions)
    new = move.inventory("new", package, versions)
    bits = 7
    policy = tmp_path / "policy"
    for release, value in ((old, 7), (new, 8)):
        policy.write_text(f"fictional = {value}\n")
        release["files"]["data/rtl_433.toml"] = bundles.sha(policy)
    monkeypatch.setattr(sensors, "table", lambda: {"fictional": ("synthetic", bits)})

    def external(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 0, stdout=b'{"model":"fictional","mic":"CRC","time":0.62}\n'
        )

    monkeypatch.setattr(listen_sensors, "run_program", external)
    folder = tmp_path / "old"
    recording.record({"release": "old"}, entry, folder, folder)
    original = decode.build(sensor)
    bits = 8
    decode.build.cache_clear()
    assert decode.build(sensor) == original
    with bundles.immutable(folder / "harvest.db") as db:
        assert db.execute(
            "SELECT state FROM interval_work WHERE decoder=?", (sensor,)
        ).fetchall() == [("empty",)]
        assert not db.execute("SELECT 1 FROM messages").fetchone()
        report = move.decide(entry, db, old, new, rerun=set(), keep={})
        assert report["dependencies"] == []
        assert report["readers"][sensor] == {"action": "rerun", "reason": "data/rtl_433.toml"}
        assert report["readers"]["observe"]["action"] == "adopt"
        keep = {sensor: "reviewed prior result"}
        kept = move.decide(entry, db, old, new, rerun=set(), keep=keep)
        assert kept["readers"][sensor]["action"] == "kept, not proved"
        forced = move.decide(entry, db, old, new, rerun={sensor}, keep=keep)
        assert forced["readers"][sensor]["action"] == "rerun"
    replacement = tmp_path / "new"
    recording.record({"release": "new"}, entry, replacement, replacement)
    with bundles.immutable(replacement / "harvest.db") as db:
        [(fields,)] = db.execute("SELECT fields FROM messages WHERE decoder=?", (sensor,))
        assert json.loads(fields)["decoder"] == sensor


def test_overlay_media_privacy(tmp_path):
    entry = example(tmp_path, 5)
    path = tmp_path / "harvest.db"
    with listen_store.run(path, {}) as (db, run):
        db.execute("INSERT INTO recordings(id,path) VALUES(1,?)", (entry["metadata"],))
        for encrypted, status in ((0, "unknown"), (1, "protected")):
            db.execute(
                """INSERT INTO calls(event_key,run,recording,utc,frequency_hz,protocol,status,encrypted,mp3,fields)
                VALUES(?,?,1,'2026-01-01T00:00:00Z',200000000,'synthetic',?,?,?, '{}')""",
                (status, run, status, encrypted, status + ".mp3"),
            )
    with bundles.immutable(path) as db:
        overlay.project(db, [(path, 1, ["synthetic"], tmp_path)])
        assert db.execute("SELECT status,mp3 FROM calls ORDER BY encrypted").fetchall() == [
            ("unknown", str(tmp_path / "audio/unknown.mp3")),
            ("protected", None),
        ]
