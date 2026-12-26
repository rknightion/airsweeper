"""Replay generated unindexed SigMF cuts without rereading their prefixes."""

import sqlite3
from compression import zstd
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

import numpy as np

from airsweeper.cli import main
from airsweeper.harvest import decode, events, parse, store
from airsweeper.sigmf import Meta, write_meta
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement, mix, write_scene

CENTRE = 200_000_000
ACTIVE = CENTRE + 31_000
RATE = 200_000


def _compressed_scene(folder, name, *, seconds=9, signal=False):
    placements = [Placement(generators()["pocsag"], ACTIVE, 28)] if signal else []
    iq = mix(placements, CENTRE, RATE, seconds, np.random.default_rng(17), tilt_db=0)
    meta = write_scene(folder, name, iq, CENTRE, RATE)
    raw = folder / meta.file
    packed = replace(meta, file=meta.file + ".zst")
    (folder / packed.file).write_bytes(zstd.compress(raw.read_bytes(), level=1))
    raw.unlink()
    write_meta(folder, packed)
    return folder / f"{name}.sigmf-meta", packed


def _cuts(path: Path, meta: Meta, spans):
    return tuple(
        {
            "name": "a" * 64,
            "start": first,
            "stop": stop,
            "warm_up": warm,
            "rate": 40_000,
            "noise": 1e-6,
            "hz": ACTIVE,
            "width": 15_000,
            "peak": 20,
            "mean": 10,
            "source_path": str(path),
            "input_meta": asdict(meta),
        }
        for first, stop, warm in spans
    )


def _work(path, meta, cuts):
    return decode.Work(
        path, meta, parse([f"{ACTIVE}:15000:packet-pocsag"]), 0, False, path.parent, True, cuts
    )


def _independent(work, tunings, *_):
    for cut in work.saved:
        tune = decode.Tuning(cut["hz"], cut["width"])
        if tune in tunings:
            yield (
                int(cut["start"] // 60),
                tune,
                events.restore(work.folder, cut),
                round(cut["stop"] * work.meta.rate_hz),
            )


def test_ordered_unindexed_replay_reads_prefix_once(tmp_path: Path) -> None:
    path, meta = _compressed_scene(tmp_path, "ordered")
    work = _work(path, meta, _cuts(path, meta, [(i + 0.25, i + 1.25, False) for i in range(4)]))
    streams = []

    class Meter(zstd.ZstdFile):
        # Record uncompressed positions reached by reading and by seeking through
        # the prefix. This excludes implementation-specific read-ahead.
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.bytes_read = 0
            streams.append(self)

        def read(self, size=-1):
            data = super().read(size)
            self.bytes_read += len(data)
            return data

        def seek(self, offset, whence=0):
            start = self.tell()
            stop = super().seek(offset, whence)
            self.bytes_read += stop if stop < start else stop - start
            return stop

    with patch.object(zstd, "ZstdFile", Meter):
        frames = list(decode.source(work, {work.requests[0].tuning}, None, None))
    assert [stop for _, _, _, stop in frames] == [round((i + 1.25) * RATE) for i in range(4)]
    assert all(stream.closed for stream in streams)
    assert sum(s.bytes_read for s in streams) == round(4.25 * RATE) * meta.sample_bytes, (
        "replay decompressed the same prefix more than once"
    )


def test_ordered_unindexed_replay_preserves_samples_and_rows(tmp_path: Path) -> None:
    path, meta = _compressed_scene(tmp_path, "paging", signal=True)
    cuts = _cuts(path, meta, [(0, 2.5, True), (2, 4.5, False), (5, 7, False), (6.5, 9, False)])
    work = _work(path, meta, cuts)
    tunings = {work.requests[0].tuning}
    other_path, other_meta = _compressed_scene(tmp_path, "noise")
    jumps = replace(
        work, saved=(*cuts, *_cuts(other_path, other_meta, [(0, 2, False)]), *cuts[1:2], *cuts[:1])
    )
    actual = list(decode.source(jumps, tunings, None, None))
    expected = list(_independent(jumps, tunings))
    for (minute, tune, channel, stop), (m, t, reference, end) in zip(actual, expected, strict=True):
        assert (minute, tune, stop, channel.rate_hz, channel.times, channel.candidate) == (
            m,
            t,
            end,
            reference.rate_hz,
            reference.times,
            reference.candidate,
        )
        np.testing.assert_array_equal(channel.iq, reference.iq)

    rows, errors, *_ = decode.scan(work, None)
    assert not errors
    with patch.object(decode, "source", _independent):
        reference, failures, *_ = decode.scan(work, None)
    assert not failures
    assert rows == reference
    assert any(
        kind == "messages" and item.get("passed")
        for row in rows.values()
        for kind, item in row.output
    )


def test_ordered_unindexed_replay_short_read_stays_retryable(tmp_path: Path, capsys) -> None:
    path, meta = _compressed_scene(tmp_path, "short", signal=True)
    with store.connect(tmp_path, {}) as (db, run):
        work = store.claim(
            db, path, parse([f"{ACTIVE}:40000:observe"]), 0, False, False, tmp_path, True, False
        )
        assert work
        output = decode.scan(work, None)
        assert not output[1]
        store.finish(db, run, work, *output)

    class Short(zstd.ZstdFile):
        def read(self, size=-1):
            # End after one full cut, without changing the indexed file identity.
            remaining = max(0, 5 * RATE * meta.sample_bytes - self.tell())
            return super().read(min(remaining, size) if size >= 0 else remaining)

    args = [
        "backfill",
        "--data",
        str(tmp_path),
        "--kind",
        "signal",
        "--read-from",
        "original",
        "--reader",
        "pocsag",
    ]
    assert main(args) == 0
    plan = capsys.readouterr().out
    assert "3 outstanding cuts" in plan and "bytes are upper bounds" in plan
    with patch.object(zstd, "ZstdFile", Short):
        assert main([*args, "--apply"]) == 1
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert (
            db.execute("select reason from backfill_failures").fetchall() == [("ValueError",)] * 3
        )
        assert db.execute("select state from interval_work where decoder='pocsag'").fetchall() == []
        assert db.execute("select count(*) from replay_times").fetchone() == (0,)
        assert main([*args, "--apply"]) == 0
        assert db.execute("select count(*) from backfill_failures").fetchone() == (0,)
        assert db.execute(
            "select count(*) from interval_work where decoder='pocsag'"
        ).fetchone() == (3,)
