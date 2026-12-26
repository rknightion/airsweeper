"""Backfill from generated SigMF pairs whose sample files can disappear."""

import hashlib
import json
import sqlite3
from compression import zstd
from contextlib import closing
from pathlib import Path

import pytest

from airsweeper.cli import main
from airsweeper.sigmf import RecordingError, meta_path
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement, resample, write_scene
from tests.helpers import record

CENTRE = 200_000_000
ACTIVE = CENTRE + 31_000
OTHER = CENTRE - 31_000
RATE = 200_000
WIDTH = 15_000
OLD_BUILD = "0" * 64


def _capture(folder):
    pager = generators()["pocsag"]
    original, reader = record(
        folder,
        [Placement(pager, hz, 28) for hz in (ACTIVE, OTHER)],
        seconds=1.9,
        centre_hz=CENTRE,
        rate_hz=RATE,
    )
    with reader:
        iq = reader.read(0, original.samples)
    args = ["harvest", "--data", str(folder), "--jobs", "1", "--retain"]
    for hz in (ACTIVE, OTHER):
        args.extend(["--channel", f"{hz}:{WIDTH}:pocsag"])
    assert main([*args, str(meta_path(folder, original.name))]) == 0
    return original, iq


def _slice(root, name, iq, original, rate, digest, *, declared=True):
    piece = write_scene(root, name, resample(iq, RATE, rate), CENTRE, rate)
    doc = meta_path(root, name)
    obj = json.loads(doc.read_bytes())
    info = obj["global"]
    info.update(
        {
            "example:slicer_version": 3,
            "example:source": original.file,
            "example:source_rate": RATE,
            "example:source_centre_hz": CENTRE,
            "example:source_sha256": digest,
            "example:step": RATE // rate,
            "example:scale": 1,
            "example:flat_width_hz": 100_000,
        }
    )
    if not declared:
        del info["airsweeper:samples"]
    doc.write_text(json.dumps(obj))
    return root / piece.file


def _arguments(folder, root):
    return [
        "backfill",
        "--data",
        str(folder),
        "--reader",
        "pocsag",
        "--decoder",
        "pocsag",
        "--frequency-hz",
        str(ACTIVE),
        "--slices",
        str(root),
    ]


def _rows(db):
    return db.execute(
        "select frequency_hz,sample_offset,protocol,fields from messages order by frequency_hz,sample_offset,id"
    ).fetchall()


def _pending(db):
    with db:
        db.execute("update interval_work set build=? where hz=?", (OLD_BUILD, ACTIVE))


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "inferred"])
def test_external_slice_backfill_falls_back(tmp_path: Path, capsys, declared: bool) -> None:
    original, iq = _capture(tmp_path)
    raw = tmp_path / original.file
    digest = hashlib.sha256(raw.read_bytes()).hexdigest()
    root = tmp_path / "slices"
    # The missing slice would win on rate if its sidecar were enough.
    _slice(root, "stale", iq, original, RATE // 2, digest, declared=declared).unlink()
    backup = None
    if declared:
        # Leave the sidecar pointing at the raw name, as an external archive may do.
        plain = _slice(root, "backup", iq, original, RATE, digest, declared=False)
        backup = plain.with_suffix(".sigmf-data.zst")
        backup.write_bytes(zstd.compress(plain.read_bytes()))
        plain.unlink()

    args = _arguments(tmp_path, root)
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        before = _rows(db)
        assert {row[0] for row in before} == {ACTIVE, OTHER}
        _pending(db)
        capsys.readouterr()
        assert main(args) == 0, "auto backfill must skip a stale external slice"
        plan = capsys.readouterr().out
        assert "1 outstanding cuts, 0 unavailable" in plan
        expected = backup if backup is not None else raw
        assert f"{expected.stat().st_size} bytes" in plan
        assert f"{int(backup is not None)} unindexed cuts" in plan
        assert _rows(db) == before
        assert db.execute("select decoder from replays").fetchall() == []

        if backup is None:
            assert main([*args, "--read-from", "slice", "--apply"]) == 1
            assert "0 outstanding cuts, 1 unavailable" in capsys.readouterr().out
            assert _rows(db) == before
        assert main([*args, "--apply"]) == 0
        after = _rows(db)
        assert [row for row in after if row[0] == OTHER] == [
            row for row in before if row[0] == OTHER
        ]
        assert [row[:3] for row in after if row[0] == ACTIVE] == [
            row[:3] for row in before if row[0] == ACTIVE
        ]
        assert db.execute("select hz,decoder from replays").fetchall() == [(ACTIVE, "pocsag")]

        _pending(db)
        raw.unlink()
        if backup is not None:
            backup.unlink()
        capsys.readouterr()
        assert main([*args, "--apply"]) == 1
        assert "0 outstanding cuts, 1 unavailable" in capsys.readouterr().out
        assert _rows(db) == after
        assert db.execute(
            "select build,state from interval_work where hz=?", (ACTIVE,)
        ).fetchall() == [(OLD_BUILD, "found")]


def test_external_slice_backfill_does_not_hide_damage(tmp_path: Path, capsys) -> None:
    original, iq = _capture(tmp_path)
    raw = tmp_path / original.file
    root = tmp_path / "slices"
    piece = _slice(
        root, "damaged", iq, original, RATE // 2, hashlib.sha256(raw.read_bytes()).hexdigest()
    )
    piece.write_bytes(piece.read_bytes()[:8])
    args = _arguments(tmp_path, root)
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        before = _rows(db)
        _pending(db)
        capsys.readouterr()
        assert main([*args, "--apply"]) == 1
        assert "1 failed, 0 completed" in capsys.readouterr().out
        assert db.execute("select reason from backfill_failures").fetchall() == [
            ("RecordingError",)
        ]
        assert _rows(db) == before
        assert db.execute("select decoder from replays").fetchall() == []

        doc = meta_path(root, "damaged")
        obj = json.loads(doc.read_bytes())
        obj["global"]["core:sample_rate"] = "invalid"
        doc.write_text(json.dumps(obj))
        with pytest.raises(RecordingError, match="not a usable SigMF file"):
            main(args)
        assert _rows(db) == before
