"""Replay generated recordings through the harvest planner, scanner and writer."""

import hashlib
import json
import sqlite3
from argparse import Namespace
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from airsweeper.harvest import backfill, decode, parse, store
from airsweeper.synth import generators
from airsweeper.synth.gen2 import query
from airsweeper.synth.keying import train
from airsweeper.synth.scene import Placement, resample, write_scene
from tests.helpers import record

CENTRE = 600_000_000
GEN2_RATE = 2_000_000
WIDTH = 400_000


def _direct(folder, path, reader, width, *, cache=False, shared=()):
    with store.connect(folder, {}) as (db, run):
        work = store.claim(
            db,
            path,
            parse([f"{CENTRE}:{width}:{name}" for name in (reader, *shared)]),
            0,
            False,
            False,
            folder,
            True,
            False,
            cache_types=(reader,) if cache else (),
            cache_limit=10_000_000 if cache else 0,
        )
        assert work
        output = decode.scan(work, None)
        assert not output[1]
        store.finish(db, run, work, *output)
    (result,) = [row for (req, _), row in output[0].items() if req.decoder == reader]
    return work, result


def _args(reader, read_from, slices=None):
    return Namespace(
        reader=reader,
        read_from=read_from,
        slices=slices,
        source="sqlite",
        decoder=reader,
        version=None,
        protocol=None,
        kind="signal",
        group=None,
        frequency_hz=None,
        after=None,
        before=None,
        dsn_file=None,
        speed=None,
        apply=True,
    )


def _replay(work, reader, width, args):
    with closing(sqlite3.connect(work.folder / "harvest.db")) as db:
        (text,) = db.execute("select cut from intervals").fetchone()
        cut = json.loads(text)
        assert backfill.locate(args, work.folder, backfill.Plan(), str(work.path), work.meta, cut)
        target = replace(work, requests=parse([f"{CENTRE}:{width}:{reader}"]), saved=(cut,))
        replay = backfill.history(target, db, args, backfill.Plan())
    assert replay
    rows, errors, *_ = decode.scan(replay, None)
    assert not errors
    (result,) = rows.values()
    return result


def _gen2(folder):
    iq = np.tile(query(12.5, "DSB"), 100)
    meta = write_scene(folder, "parent", iq, CENTRE, GEN2_RATE)
    return folder / "parent.sigmf-meta", meta, iq


def _query_result(result):
    ((kind, item),) = result.output
    assert kind == "observations"
    return item["mode"], item["facts"], item["rate_hz"], item["sample_offset"]


def test_original_gen2_keeps_query_rate(tmp_path: Path) -> None:
    path, _, _ = _gen2(tmp_path)
    work, direct = _direct(tmp_path, path, "gen2-query", WIDTH)
    (cut,) = direct.cuts
    assert cut["index_only"] and cut["rate"] == GEN2_RATE
    expected = ("gen2", {"queries": 100}, GEN2_RATE, 0)
    assert _query_result(direct) == expected

    replay = _replay(work, "gen2-query", WIDTH, _args("gen2-query", "original"))
    assert _query_result(replay) == expected, "original replay lost checked Gen2 queries"
    assert replay.output == direct.output


def test_reader_minimum_raises_rate_of_observer_cut(tmp_path: Path) -> None:
    meta, source = record(
        tmp_path,
        [Placement(generators()["dme"], CENTRE, 26)],
        seconds=0.5,
        seed=2,
        centre_hz=CENTRE,
        rate_hz=4_800_000,
    )
    source.close()
    path = tmp_path / f"{meta.name}.sigmf-meta"
    work, observed = _direct(tmp_path / "observed", path, "observe", WIDTH, cache=True)
    (cut,) = observed.cuts
    assert cut["sigmf"] and cut["rate"] == 1_000_000
    _, direct = _direct(tmp_path / "direct", path, "packet-dme", WIDTH)
    assert direct.cuts[0]["rate"] == 2_400_000

    def measurements(result):
        return [
            (item["sample_offset"], item["facts"]["variant"], item["facts"]["measurements"])
            for kind, item in result.output
            if kind == "observations" and item["mode"] == "dme"
        ]

    expected = measurements(direct)
    assert expected
    replay = _replay(work, "packet-dme", WIDTH, _args("packet-dme", "auto"))
    assert measurements(replay) == expected
    assert not backfill.locate(
        _args("packet-dme", "cache"), work.folder, backfill.Plan(), str(path), meta, cut.copy()
    )


@pytest.mark.parametrize(
    ("shared", "expected_rate"), [((), 25_000), (("gen2-query",), 100_000)], ids=["width", "shared"]
)
def test_original_narrow_reader_keeps_cut_rate(tmp_path: Path, shared, expected_rate) -> None:
    rate, width = 100_000, 10_000
    iq = np.pad(train(0.01, rate), rate // 10, mode="edge")
    write_scene(tmp_path, "narrow", iq.astype(np.complex64), CENTRE, rate)
    work, direct = _direct(
        tmp_path, tmp_path / "narrow.sigmf-meta", "carrier-keying", width, shared=shared
    )
    ((kind, item),) = direct.output
    assert kind == "observations" and item["rate_hz"] == expected_rate
    assert item["facts"]["slow"]["morse"] >= 1

    replay = _replay(work, "carrier-keying", width, _args("carrier-keying", "original"))
    assert replay.output == direct.output


def test_low_rate_slice_leaves_checked_result_retryable(tmp_path: Path, capsys) -> None:
    path, meta, iq = _gen2(tmp_path)
    _, direct = _direct(tmp_path, path, "gen2-query", WIDTH)
    assert _query_result(direct) == ("gen2", {"queries": 100}, GEN2_RATE, 0)
    root = tmp_path / "slices"
    digest = hashlib.sha256((tmp_path / meta.file).read_bytes()).hexdigest()

    def add_slice(name, rate):
        write_scene(root, name, resample(iq, GEN2_RATE, rate), CENTRE, rate)
        document = root / f"{name}.sigmf-meta"
        obj = json.loads(document.read_bytes())
        obj["global"].update(
            {
                "example:slicer_version": 3,
                "example:source": meta.file,
                "example:source_rate": GEN2_RATE,
                "example:source_centre_hz": CENTRE,
                "example:source_sha256": digest,
                "example:step": GEN2_RATE // rate,
                "example:scale": 1,
                "example:flat_width_hz": 600_000,
            }
        )
        document.write_text(json.dumps(obj))

    args = _args("gen2-query", "slice", root)
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        events = "select protocol,sample_offset,fields from observations"
        ledger = "select build,state from interval_work"
        before = db.execute(events).fetchall()
        # Make the cut outstanding without deleting its previous good result.
        old_build = "0" * 64
        db.execute("update interval_work set build=?", (old_build,))
        db.commit()
        add_slice("low", 1_000_000)
        assert not backfill.run(tmp_path, args), "low-rate external slice was not unavailable"
        assert "0 outstanding cuts, 1 unavailable" in capsys.readouterr().out
        assert db.execute(events).fetchall() == before
        assert db.execute(ledger).fetchall() == [(old_build, "found")]
        assert not db.execute("select 1 from replays").fetchall()

        add_slice("full", GEN2_RATE)
        assert backfill.run(tmp_path, args)
        ((protocol, first, fields),) = db.execute(events).fetchall()
        ((old_protocol, old_first, old_fields),) = before
        assert (protocol, first, json.loads(fields)) == (
            old_protocol,
            old_first,
            json.loads(old_fields),
        )
        assert db.execute(ledger).fetchall() == [(decode.build("gen2-query"), "found")]
        assert db.execute("select decoder from replays").fetchall() == [("gen2-query",)]
