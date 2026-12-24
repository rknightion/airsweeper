"""A release change must leave completed synthetic recordings under their original pin."""

import sqlite3
from contextlib import closing

import pytest

from airsweeper import harvest
from airsweeper.harvest import checkpoint, decode, progress, service, store
from tests.helpers import record


def test_stopped_upgrade_keeps_completed_inputs_and_restarts_open_ones(tmp_path, monkeypatch):
    files = []
    for i in range(2):
        meta, reader = record(
            tmp_path, [], seconds=0.1, centre_hz=200000000, rate_hz=200000, seed=i + 1, name=f"s{i}"
        )
        reader.close()
        files.append((tmp_path / meta.file).with_suffix(".sigmf-meta"))
    channels = ["200030000:15000:observe"]
    settings = {"workers": 1}
    command = ["reader"]
    plan = tmp_path / "plan"
    plan.write_text("same two inputs")
    old = tmp_path / "old"
    old.mkdir()
    source = old / "previous.py"
    source.write_text("# earlier release")
    manifest = tmp_path / "launch.json"
    previous = service.identity(command, settings, [plan], package=old)
    progress.write(manifest, {"sha256": previous})
    prior_build = "1" * 64
    assert harvest.run(tmp_path, files[:1], channels, 1, 0, False, False, retain=True)
    with store.connect(tmp_path, {}) as (db, _):
        work = store.claim(
            db, files[1], harvest.parse(channels), 0, False, False, tmp_path, True, False
        )
        unfinished = checkpoint.path(work)
        unfinished.mkdir(parents=True)
        marker = unfinished / "settings.json"
        marker.write_text("{}")
        with db:
            db.execute(
                "update observations set fields=json_set(fields,'$.decoder_version',?)",
                (prior_build,),
            )
            db.execute("update work set settings=json_set(settings,'$.build',?)", (prior_build,))
    progress.write(tmp_path / "progress.json", {"state": "stopped"})
    active = "active"
    monkeypatch.setattr(
        service, "system", lambda *a, **kw: f"ActiveState={active}\nFreezerState=running\n"
    )
    launched = []
    monkeypatch.setattr(service.subprocess, "run", lambda cmd, **kw: launched.append(cmd))

    def upgrade(digest=prior_build, replacement=plan):
        return service.upgrade(
            tmp_path,
            "test.service",
            command,
            settings,
            [replacement],
            previous_sources=[plan],
            previous_package=old,
            previous_builds={"observe": digest},
        )

    with pytest.raises(ValueError, match="stopped"):
        upgrade()
    active = "inactive"
    plan.write_text("different plan")
    with pytest.raises(ValueError, match="previous"):
        upgrade()
    plan.write_text("same two inputs")
    with pytest.raises(ValueError, match="changed"):
        service.control(tmp_path, "test.service", "resume", command, settings, sources=[plan])
    other = tmp_path / "new"
    other.mkdir()
    alternate = other / plan.name
    alternate.write_text("new recordings")
    with pytest.raises(ValueError, match="input plan"):
        upgrade(replacement=alternate)
    with pytest.raises(ValueError, match="different reader build"):
        upgrade(decode.build("observe"))
    assert progress.read(manifest) == {"sha256": previous}
    current = service.identity(command, settings, [plan])
    assert upgrade() == current
    assert not launched
    service.control(tmp_path, "test.service", "resume", command, settings, sources=[plan])
    assert len(launched) == 1
    assert f"--setenv=AIRSWEEPER_HARVEST_PIN={current}" in launched[0]
    monkeypatch.undo()
    monkeypatch.setenv("AIRSWEEPER_HARVEST_PIN", previous)
    with pytest.raises(ValueError, match="approved"), store.connect(tmp_path, {}):
        pytest.fail("an obsolete pin must not open the writer")
    monkeypatch.setenv("AIRSWEEPER_HARVEST_PIN", current)
    assert harvest.run(tmp_path, files, channels, 1, 0, False, False, retain=True, checkpoint=True)
    assert marker.read_text() == "{}"
    assert harvest.run(tmp_path, files, channels, 1, 0, False, False, retain=True, checkpoint=True)
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select attempts,state from work order by path").fetchall() == [
            (1, "done"),
            (2, "done"),
        ]
        assert db.execute(
            "select distinct v.pin from observations o join harvest_releases v on o.run=v.run order by o.run"
        ).fetchall() == [(previous,), (current,)]
