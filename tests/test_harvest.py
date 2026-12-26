"""Replay generated channels through the command and inspect the durable results."""

import sqlite3
from compression import zstd
from contextlib import closing
from pathlib import Path

import pytest

from airsweeper.cli import main
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement
from tests.helpers import record

CENTRE = 200_000_000
ACTIVE = CENTRE + 31_000
QUIET = CENTRE - 42_000


def test_backfill_filter_values_stay_bound() -> None:
    from argparse import Namespace

    from airsweeper.harvest.backfill import where

    args = Namespace(
        decoder="one?",
        version=3,
        protocol="two%s",
        kind="frame",
        group="three'four",
        frequency_hz=200000000,
        after="2026-01-02T01:00:00+01:00",
        before="2026-01-02T00:10:00Z",
    )
    condition, values = where(args)
    assert condition == (
        "origin=? and build_id=? and protocol=? and kind=? and group_id=? and hz=? "
        "and at_utc>=? and at_utc<?"
    )
    assert values == [
        "one?",
        3,
        "two%s",
        "frame",
        "three'four",
        200000000,
        "2026-01-02T00:00:00.000000Z",
        "2026-01-02T00:10:00.000000Z",
    ]
    assert where(Namespace(**dict.fromkeys(vars(args)))) == ("true", [])


def test_replay(tmp_path: Path) -> None:
    # The signal starts behind an empty two-second window.
    generator = generators()["pocsag"]
    meta, reader = record(
        tmp_path,
        [Placement(generator, ACTIVE, 24, start_s=2.5)],
        seconds=6.37,
        centre_hz=CENTRE,
        rate_hz=200_000,
    )
    reader.close()
    data = tmp_path / meta.file
    samples = data.read_bytes()
    args = [
        "harvest",
        "--data",
        str(tmp_path),
        "--channel",
        f"{ACTIVE}:15000:pocsag",
        "--channel",
        f"{QUIET}:15000:pocsag",
        "--gate",
        "--audit",
        "0",
        str(tmp_path),
    ]
    assert main(args) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        hit = "select state,protocol,certainty,checked_words from harvest where decoder='pocsag' and hz=?"
        actual = db.execute(hit, (ACTIVE,)).fetchone()
        assert actual[:3] == ("found", "pocsag", "decoded")
        assert actual[3] >= 8
        assert db.execute(hit, (QUIET,)).fetchone() == ("skipped", "", "unknown", 0)
        assert main(args) == 0
        assert db.execute("select hz,attempts from work order by hz").fetchall() == [
            (QUIET, 1),
            (ACTIVE, 1),
        ]
        # A changed channel plan must not replay existing tunings.
        extra = [*args, "--channel", f"{ACTIVE}:15000:flex"]
        assert main(extra) == 0
        assert db.execute(
            "select decoder,attempts from work where hz=? order by decoder", (ACTIVE,)
        ).fetchall() == [("flex", 1), ("pocsag", 1)]
        assert data.read_bytes() == samples
        data.with_suffix(".sigmf-data.zst").write_bytes(zstd.compress(samples))
        data.unlink()
        assert main(args) == 0
        assert db.execute(hit, (ACTIVE,)).fetchone() == actual
        # A damaged sample stream must not publish partial or empty results.
        data.write_bytes(samples[:-1])
        assert main(args) == 1
        assert db.execute("select result from runs order by id desc limit 1").fetchone() == (
            "failed",
        )
        assert db.execute("select state from work where decoder='pocsag'").fetchall() == [
            ("error",),
            ("error",),
        ]
        assert db.execute(
            "select checked_words from result where decoder='pocsag' and hz=?", (ACTIVE,)
        ).fetchone() == (actual[3],)
        assert not db.execute(hit, (ACTIVE,)).fetchone()
        data.write_bytes(samples)
        args[args.index("--audit") + 1] = "100"
        assert main(args) == 0
        assert db.execute(hit, (ACTIVE,)).fetchone() == actual
        assert db.execute(
            "select state,sampled from harvest where decoder='pocsag' and hz=?", (QUIET,)
        ).fetchone() == (
            "empty",
            1,
        )
        db.execute("update work set state='running' where hz=?", (QUIET,))
        db.commit()
        assert main(args) == 0
        assert db.execute("select state,attempts from work where hz=?", (QUIET,)).fetchone() == (
            "done",
            5,
        )


def test_unknown(tmp_path: Path) -> None:
    assert (
        main(["harvest", "--data", str(tmp_path), "--channel", "123:4000:unknown", str(tmp_path)])
        == 2
    )
    assert not (tmp_path / "harvest.db").exists()


def test_saved_interval(tmp_path: Path) -> None:
    meta, reader = record(
        tmp_path,
        [Placement(generators()["pocsag"], ACTIVE, 24, start_s=0.5)],
        seconds=8,
        centre_hz=CENTRE,
        rate_hz=200_000,
    )
    reader.close()
    source = tmp_path / meta.file
    name = source.with_suffix(".sigmf-meta")
    import json

    info = json.loads(name.read_text())
    info["global"].pop("airsweeper:samples", None)
    name.write_text(json.dumps(info))
    compressed = source.with_suffix(".sigmf-data.zst")
    compressed.write_bytes(zstd.compress(source.read_bytes()))
    source.unlink()
    source = compressed
    args = [
        "harvest",
        "--data",
        str(tmp_path),
        "--gate",
        "--audit",
        "0",
        "--channel",
        f"{ACTIVE}:15000:observe",
        str(name),
    ]
    assert main(args) == 2
    args.extend(["--retain", "--cache-type", "observe", "--cache-mb", "5"])
    assert main(args) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        actual = db.execute(
            "select sample_offset,frequency_hz,width_hz,duration_s,level_db,group_id from observations"
        ).fetchall()
        assert len(actual) >= 1 and actual[0][1:3] == (ACTIVE, 15000)
        assert 0.49 * meta.rate_hz <= actual[0][0] < meta.rate_hz and 0 < actual[0][3] < 8
        assert actual[0][4] is not None and actual[0][5]
        assert not db.execute("select count(*) from messages").fetchone()[0]
        name.unlink()
        source.unlink()
        args[args.index("--channel") + 1] = f"{ACTIVE}:15000:pocsag"
        args.append("--from-cache")
        assert main(args) == 0
        query = "select count(*),count(text),sum(passed),count(distinct event_key) from messages"
        before = db.execute(query).fetchone()
        assert before[0] > 0 and before[0] == before[2] == before[3]
        assert db.execute("select count(*) from recordings").fetchone() == (1,)
        assert main(args) == 0
        assert main([*args, "--repeat"]) == 0
        assert db.execute(query).fetchone() == before
        cut = next((tmp_path / "intervals").glob("*.sigmf-data.zst"))
        cut.write_bytes(b"broken")
        assert main([*args, "--repeat"]) == 1
        assert db.execute(query).fetchone() == before
        assert db.execute("select count(*) from observations").fetchone() == (len(actual),)


def test_one_detector_result_counts_once(tmp_path: Path) -> None:
    from unittest.mock import patch

    import numpy as np

    from airsweeper import telemetry
    from airsweeper.harvest import decode, parse
    from airsweeper.synth.scene import write_scene
    from airsweeper.synth.telemetry import four_level

    iq = four_level(np.random.default_rng(9), 0.2)
    meta = write_scene(tmp_path, "one", iq, CENTRE, 48_000)
    plan = parse([f"{CENTRE}:15000:telemetry"])
    work = decode.Work(tmp_path / "one.sigmf-meta", meta, plan, 0, False, tmp_path, True)
    with patch.object(telemetry, "start") as start:
        rows, errors, _, _ = decode.scan(work, None)
    assert not errors
    result = rows[plan[0], 0]
    assert result.frames == 1
    assert [(kind, item["passed"]) for kind, item in result.output] == [("messages", True)]
    job = start.return_value
    job.outcome.assert_called_once_with("telemetry", 1)
    job.rows.assert_called_once_with(1)
    stats = job.stage.call_args.kwargs
    assert (stats["results"], stats["passed"]) == (1, 1)


def test_mixed_readers(tmp_path: Path) -> None:
    import numpy as np

    from airsweeper.synth import telemetry, trunking
    from airsweeper.synth.scene import write_scene

    gen = np.random.default_rng(9)
    for name, make in (("one", trunking.make_mpt1327), ("two", telemetry.four_level)):
        write_scene(tmp_path, name, make(gen, 3), CENTRE, 48_000)
    _, reader = record(
        tmp_path,
        [Placement(generators()["aprs"], ACTIVE, 30)],
        seconds=12,
        centre_hz=CENTRE,
        rate_hz=200_000,
    )
    reader.close()
    args = [
        "harvest",
        "--data",
        str(tmp_path),
        "--retain",
        "--channel",
        f"{CENTRE}:15000:mpt",
        "--channel",
        f"{CENTRE}:15000:telemetry-4fsk",
        "--channel",
        f"{ACTIVE}:15000:listen-aprs",
        str(tmp_path),
    ]
    assert main(args) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:

        def totals():
            return dict(
                db.execute(
                    "select protocol,count(*) from messages where passed=1 and sample_offset>=0 group by protocol"
                )
            )

        before = totals()
        assert before["aprs"] >= 1 and before["mpt"] >= 1 and before["telemetry-4fsk"] >= 1
        assert db.execute("select count(*) from positions").fetchone() == (before["aprs"],)
        assert db.execute("select count(*) from messages where length(raw)>0").fetchone() == (
            before["mpt"] + before["telemetry-4fsk"],
        )
        db.execute("update work set state='running'")
        db.commit()
        assert main(args) == 0
        assert before == totals()


def test_packet_window(tmp_path: Path) -> None:
    """The page reader gives one time for several events, plus codeword totals."""
    from unittest.mock import patch

    from airsweeper import telemetry
    from airsweeper.harvest import parse, store
    from airsweeper.harvest.decode import scan

    meta, reader = record(
        tmp_path,
        [Placement(generators()["pocsag"], ACTIVE, 24)],
        seconds=3,
        centre_hz=CENTRE,
        rate_hz=200_000,
    )
    reader.close()
    name = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    plan = parse([f"{ACTIVE}:15000:packet-pocsag"])
    frames = [(0.25, "BCH", {"text": text, "time_window_s": 1.0}) for text in ("alpha", "beta")]
    telemetry.init("radio-harvest")
    try:
        with (
            store.connect(tmp_path, {}) as (db, run_id),
            patch(
                "airsweeper.harvest.events.read_checks", return_value=(frames, (14, 2))
            ) as decoder,
            patch.object(telemetry, "start") as start_job,
        ):
            for saved in (False, True):
                work = store.claim(
                    db,
                    name,
                    plan,
                    0,
                    False,
                    False,
                    tmp_path,
                    True,
                    saved,
                    ("packet-pocsag",),
                    5000000,
                )
                assert work
                result = scan(work, None)
                assert not result[1]
                store.finish(db, run_id, work, *result)
            assert decoder.call_count == 2
            start_job.assert_called_with(parent=None, kind="worker")
            task = start_job.return_value
            # Neither mocked page has a measured address time. Keep
            # both energy bursts as well as the two checked messages.
            task.rows.assert_called_with(4)
            assert (
                db.execute("select count(*) from observations where protocol='unknown'").fetchone()[
                    0
                ]
                == 2
            )
            task.outcome.assert_called_with("packet-pocsag", 2)
            task.reader.assert_called_with("packet-pocsag")
            stats = task.stage.call_args.kwargs
            assert (stats["passed"], stats["failed"], stats["results"]) == (14, 2, 2)
            assert len(stats["build"]) == 64 and stats["version"] == plan[0].version
            assert [
                tuple(v)
                for v in db.execute(
                    "select from_cache,passed,failed,frames from packet_checks order by 1"
                )
            ] == [(0, 14, 2, 2), (1, 14, 2, 2)]
            assert [
                tuple(v)
                for v in db.execute("select sample_offset,text from messages order by text")
            ] == [(50_000, "alpha"), (50_000, "beta")]
    finally:
        telemetry.shutdown()


def test_analogue_rates(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    import numpy as np
    import pytest

    from airsweeper import listen
    from airsweeper.harvest import events, parse
    from airsweeper.harvest.stream import windows

    meta, reader = record(tmp_path, [], seconds=0.2, centre_hz=CENTRE, rate_hz=400_000)
    reader.close()
    name = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    for mode in sorted(events.ANALOGUE):
        width = 15_000
        (request,) = parse([f"{CENTRE}:{width}:listen-{mode}"])
        _, _, channel, _ = next(windows(name, meta, {request.tuning}))
        batch = SimpleNamespace(calls=[], messages=[], positions=[], retry=[])
        with patch.object(listen, "decode_channel", create=True, return_value=batch) as decode:
            assert not list(events.voice(meta, channel, mode, tmp_path, name))
            cut, _, iq, selected = decode.call_args.args
            assert cut.rate == meta.rate_hz and cut.first == 0
            assert selected == mode and iq.dtype == np.complex64 and iq.size == 48_000 // 5
            with pytest.raises(ValueError, match="metadata only"):
                list(events.voice(meta, channel, "broadcast-fm", tmp_path, name))
    with pytest.raises(ValueError):
        parse([f"{CENTRE}:180000:listen-broadcast-fm"])


def test_retained_call_identity(tmp_path: Path) -> None:
    """An encoder may produce different bytes for the same checked call."""
    from unittest.mock import patch

    from airsweeper import listen
    from airsweeper.harvest import events
    from airsweeper.harvest.stream import Tuning, windows

    meta, reader = record(tmp_path, [], seconds=0.2, centre_hz=CENTRE, rate_hz=400_000)
    reader.close()
    name = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    _, _, channel, _ = next(windows(name, meta, {Tuning(CENTRE, 15_000)}))

    def encode(cut, hz, iq, mode, *, work):
        (work / "call.mp3").write_bytes(next(payloads))
        return listen.Batch(
            calls=[
                {
                    "file": "call.mp3",
                    "utc": cut.start.isoformat(),
                    "status": "audio",
                    "slot": 1,
                    "mode": mode,
                    "frequency_hz": hz,
                }
            ]
        )

    names = []
    payloads = iter((b"first", b"repeat"))
    for _ in range(2):
        with patch.object(listen, "decode_channel", side_effect=encode):
            ((_, row),) = events.voice(meta, channel, "dmr", tmp_path, name)
        names.append(row["file"])
    assert names[0] == names[1]
    assert list((tmp_path / "audio").iterdir()) == [tmp_path / "audio" / names[0]]
    assert (tmp_path / "audio" / names[0]).read_bytes() == b"first"


def test_backfill(tmp_path: Path, capsys) -> None:
    """Filter by original evidence, add one decoder, compare to full, repeat idempotently."""
    meta, reader = record(
        tmp_path,
        [Placement(generators()["pocsag"], ACTIVE, 24)],
        seconds=5,
        centre_hz=CENTRE,
        rate_hz=200_000,
    )
    reader.close()
    name = str((tmp_path / meta.file).with_suffix(".sigmf-meta"))

    def harvest(folder, reader):
        assert (
            main(
                [
                    "harvest",
                    "--retain",
                    "--data",
                    str(folder),
                    "--channel",
                    f"{ACTIVE}:15000:{reader}",
                    name,
                ]
            )
            == 0
        )

    def results(folder):
        with closing(sqlite3.connect(folder / "harvest.db")) as db:
            return db.execute("select event_key,fields from messages order by event_key").fetchall()

    direct = tmp_path / "direct"
    later = tmp_path / "later"
    harvest(direct, "pocsag")
    harvest(later, "observe")
    args = [
        "backfill",
        "--data",
        str(later),
        "--reader",
        "pocsag",
        "--kind",
        "signal",
        "--frequency-hz",
        str(ACTIVE),
    ]
    assert main(args) == 0
    assert "1 outstanding cuts" in capsys.readouterr().out
    assert main([*args, "--decoder", "untried", "--apply"]) == 0
    assert not results(later)
    assert main([*args, "--apply"]) == 0
    assert results(direct) == results(later) and results(later)
    before = (later / "harvest.db").read_bytes()
    assert main([*args, "--apply"]) == 0
    assert "0 outstanding cuts" in capsys.readouterr().out
    assert before == (later / "harvest.db").read_bytes()


def test_backfill_uses_indexed_metadata_name(tmp_path: Path) -> None:
    import json

    meta, reader = record(
        tmp_path,
        [Placement(generators()["pocsag"], ACTIVE, 24)],
        seconds=4,
        centre_hz=CENTRE,
        rate_hz=200_000,
    )
    reader.close()
    (tmp_path / meta.file).rename(tmp_path / "samples.ci16")
    sidecar = (tmp_path / "scene.sigmf-meta").rename(tmp_path / "capture.sigmf-meta")
    data = json.loads(sidecar.read_text())
    data["global"]["airsweeper:file"] = "samples.ci16"
    sidecar.write_text(json.dumps(data))
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--channel",
                f"{ACTIVE}:15000:observe",
                "--retain",
                str(sidecar),
            ]
        )
        == 0
    )
    replay = [
        "backfill",
        "--reader",
        "pocsag",
        "--kind",
        "signal",
        "--read-from",
        "original",
        "--data",
        str(tmp_path),
        "--apply",
    ]
    assert main(replay) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select count(*) from messages").fetchone()[0] > 0
        assert db.execute(
            "select path from interval_work where decoder='pocsag' and state='found'"
        ).fetchall() == [(str(sidecar),)]
    assert main(replay) == 0


def test_raw_backfill(tmp_path: Path) -> None:
    meta, reader = record(
        tmp_path,
        [Placement(generators()["pocsag"], ACTIVE, 24)],
        seconds=4,
        centre_hz=CENTRE,
        rate_hz=200_000,
    )
    reader.close()
    data = tmp_path / meta.file
    name = data.with_suffix(".sigmf-meta")
    samples = data.read_bytes()
    data.with_suffix(".sigmf-data.zst").write_bytes(zstd.compress(samples))
    data.unlink()
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--channel",
                f"{ACTIVE}:15000:observe",
                "--retain",
                str(name),
            ]
        )
        == 0
    )
    import hashlib
    import json

    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        digest = hashlib.sha256(data.with_suffix(".sigmf-data.zst").read_bytes()).hexdigest()
        assert (
            json.loads(db.execute("select cut from intervals").fetchone()[0])["source_sha256"]
            == digest
        )
    args = [
        "backfill",
        "--reader",
        "pocsag",
        "--kind",
        "signal",
        "--read-from",
        "original",
        "--data",
        str(tmp_path),
    ]
    assert main([*args, "--apply"]) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select count(*) from messages").fetchone()[0] > 0
        assert db.execute(
            "select count(*) from interval_work where decoder='pocsag' and state='found'"
        ).fetchone() == (1,)
        assert main([*args, "--reader", "flex", "--apply"]) == 0
        assert db.execute(
            "select count(*) from interval_work where decoder='flex' and state='empty'"
        ).fetchone() == (1,)


def test_signal_only_capture(tmp_path: Path) -> None:
    """Detect the broadcast before the general observer. No hold, audio or IQ."""
    meta, reader = record(
        tmp_path,
        [Placement(generators()["wfm"], CENTRE, 28)],
        seconds=1.25,
        centre_hz=CENTRE,
        rate_hz=500_000,
    )
    reader.close()
    name = str((tmp_path / meta.file).with_suffix(".sigmf-meta"))
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--retain",
                "--channel",
                f"{CENTRE}:180000:observe",
                "--channel",
                f"{CENTRE}:180000:broadcast-fm",
                name,
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute(
            "select protocol,json_extract(fields,'$.metadata_only') from observations"
        ).fetchall() == [("wfm", 1)]
        assert db.execute("select count(*) from intervals").fetchone() == (0,)
    assert not (tmp_path / "audio").exists()
    assert not (tmp_path / "intervals").exists()


def test_slice_backfill(tmp_path: Path) -> None:
    import json

    from airsweeper.synth.scene import write_scene

    meta, reader = record(
        tmp_path,
        [Placement(generators()["pocsag"], ACTIVE, 24)],
        seconds=4,
        centre_hz=CENTRE,
        rate_hz=200_000,
    )
    name = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--retain",
                "--channel",
                f"{ACTIVE}:15000:observe",
                str(name),
            ]
        )
        == 0
    )
    import hashlib

    expected = hashlib.sha256((tmp_path / meta.file).read_bytes()).hexdigest()
    assert not (tmp_path / "intervals").exists()
    root = tmp_path / "slices"
    piece = write_scene(root, "slice", reader.read(0, meta.samples), meta.centre_hz, meta.rate_hz)
    reader.close()
    (tmp_path / meta.file).unlink()
    name.unlink()
    doc = (root / piece.file).with_suffix(".sigmf-meta")
    obj = json.loads(doc.read_bytes())
    obj["global"].update(
        {
            "example:slicer_version": 3,
            "example:source": meta.file,
            "example:source_rate": meta.rate_hz,
            "example:step": 1,
            "example:source_centre_hz": meta.centre_hz,
            "example:scale": 1,
            "example:flat_width_hz": 60_000,
        }
    )
    doc.write_text(json.dumps(obj))
    args = [
        "backfill",
        "--reader",
        "pocsag",
        "--read-from",
        "auto",
        "--slices",
        str(root),
        "--data",
        str(tmp_path),
        "--apply",
    ]
    assert main(args) != 0
    obj["global"]["example:flat_width_hz"] = 100_000
    obj["global"]["example:source_sha256"] = "f" * 64
    doc.write_text(json.dumps(obj))
    assert main(args) != 0
    obj["global"]["example:source_sha256"] = expected
    doc.write_text(json.dumps(obj))
    assert main(args) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select count(*) from messages").fetchone()[0] > 0


def test_uncertain_measurement(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    from airsweeper.harvest import events
    from airsweeper.harvest.decode import MODULES
    from airsweeper.harvest.stream import Tuning, windows

    meta, reader = record(tmp_path, [], seconds=1, centre_hz=CENTRE, rate_hz=200_000)
    reader.close()
    name = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    _, _, channel, stop = next(windows(name, meta, {Tuning(ACTIVE, 15_000)}))
    values = {
        "certainty": "measured",
        "measurements": [{"name": "level", "value": 1}],
        "parties": [{"scheme": "example", "value": "example"}],
    }
    module = SimpleNamespace(read=lambda *_: [(0.1, None, values)])
    with (
        patch.dict(MODULES, {"eurochron": "listen_sensors"}),
        patch("importlib.import_module", return_value=module),
    ):
        for keep in (True, False):
            rows, counts = events.packets(meta, channel, "packet-eurochron", keep)
            events.annotate(rows, channel, "packet-eurochron", "test", 0, stop, meta.rate_hz)
            ((kind, row),) = rows
            assert counts is None and kind == "observations" and "passed" not in row
            assert row["duration_s"] == 0.9 and row["length_samples"] == 180000
            assert ("parties" in row) is keep and ("measurements" in row) is keep


def test_local_burst_thresholds(tmp_path: Path) -> None:
    from airsweeper.harvest import events
    from airsweeper.harvest.stream import Tuning, windows

    meta, reader = record(tmp_path, [], seconds=2.25, centre_hz=CENTRE, rate_hz=500_000)
    reader.close()
    name = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    _, _, channel, _ = next(windows(name, meta, {Tuning(ACTIVE, 90000)}))
    sizes = []

    def checked(iq, rate, mode):
        sizes.append((rate, len(iq)))
        for t in {1: [1.05], 2: [0.05001, 0.5], 3: []}[len(sizes)]:
            yield t, "CRC", {"frame_hex": "0102"}

    assert [t for t, _, _ in events.short_packets(channel, "fhss-23000", checked)] == [1.05, 1.5]
    assert sizes == [(100_000, 120_000), (100_000, 120_000), (100_000, 25_000)]
    # The E9CA reader now chooses the cuts at the envelope edges.
    sizes.clear()
    assert [t for t, _, _ in events.short_packets(channel, "e9ca", checked)] == [1.05]
    assert sizes == [(100_000, 225_000)]


def test_checked_frame_in_two_cuts() -> None:
    from airsweeper.harvest.decode import Result

    result = Result(frames=4)
    result.output = [
        ("messages", {"decoded": {"frame_hex": body}, "passed": True, "sample_offset": offset})
        for offset, body in [(1000, "01"), (1001, "01"), (1001, "02"), (2900, "01")]
    ]
    result.distinct_packets(100_000)
    assert result.frames == 3
    # The observation writer keeps the last containing window on conflict.
    assert [row["sample_offset"] for _, row in result.output] == [1001, 1001, 2900]


def test_registered_packet_version(monkeypatch) -> None:
    import sys
    from types import ModuleType
    from unittest.mock import patch

    from airsweeper.harvest import parse
    from airsweeper.harvest.decode import MODULES

    module = ModuleType("airsweeper.listen_mpt")
    vars(module)["VERSION"] = 3
    # Keep detectors imported by parse() available to the cached registry.
    monkeypatch.setitem(sys.modules, "airsweeper.listen_mpt", module)
    monkeypatch.setitem(sys.modules, "airsweeper.example", module)
    with patch.dict(MODULES, {"dmr": "example"}):
        assert parse([f"{ACTIVE}:15000:mpt"])[0].version == 3
        assert parse([f"{ACTIVE}:15000:packet-dmr"])[0].version == 3


def test_replace_recording_invalidates_old_intervals(tmp_path: Path) -> None:
    import json
    from unittest.mock import patch

    import pytest

    from airsweeper.harvest import parse, store
    from airsweeper.harvest.decode import scan

    name = tmp_path / "scene.sigmf-meta"
    plan = parse([f"{ACTIVE}:15000:observe", f"{QUIET}:15000:observe"])
    with store.connect(tmp_path, {}) as (db, ident):

        def run(seconds, requests):
            _, reader = record(tmp_path, [], seconds=seconds, centre_hz=CENTRE, rate_hz=200000)
            reader.close()
            work = store.claim(db, name, requests, 0, False, False, tmp_path, True, False)
            assert work
            result = scan(work, None)
            assert not result[1]
            store.finish(db, ident, work, *result)

        def checksums():
            return [json.loads(v[0])["checksum"] for v in db.execute("select cut from intervals")]

        run(2, plan)
        old = checksums()
        assert len(old) == 2
        with (
            patch.object(store.listen_store, "replace", side_effect=ValueError),
            pytest.raises(ValueError),
        ):
            run(1, plan[:1])
        assert checksums() == old
        run(1, plan[:1])
        assert len(checksums()) == 1 and checksums()[0] not in old
        assert store.cached(db, name, plan[1:], tmp_path, True) is None
        assert (
            db.execute("select count(*) from interval_work where hz=?", (QUIET,)).fetchone()[0] == 0
        )


def test_metadata_only_survives_later_readers(tmp_path: Path) -> None:
    meta, reader = record(
        tmp_path,
        [Placement(generators()["wfm"], CENTRE, 28)],
        seconds=1.25,
        centre_hz=CENTRE,
        rate_hz=500000,
    )
    reader.close()
    name = str((tmp_path / meta.file).with_suffix(".sigmf-meta"))
    base = ["harvest", "--data", str(tmp_path), "--retain", name]
    assert main([*base, "--channel", f"{CENTRE}:180000:broadcast-fm"]) == 0
    other = CENTRE + 170000
    assert main([*base, "--channel", f"{CENTRE}:180000:observe"]) == 0
    assert (
        main([*base, "--channel", f"{CENTRE}:15000:observe", "--channel", f"{other}:15000:observe"])
        == 0
    )
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select hz from intervals").fetchall() == [(other,)]
        assert db.execute(
            "select protocol from observations where frequency_hz=?", (CENTRE,)
        ).fetchall() == [("wfm",)]
        assert db.execute(
            "select state from result where decoder='observe' and hz=?", (CENTRE,)
        ).fetchall() == [("skipped",), ("skipped",)]


def test_real_analogue_harvest(tmp_path: Path) -> None:
    import shutil
    import subprocess

    import numpy as np
    import pytest

    from airsweeper.synth import analogue
    from airsweeper.synth.scene import mix, write_scene

    if not shutil.which("ffmpeg"):
        pytest.skip("needs the real FFmpeg MP3 encoder")
    for mode, generate in [("am", analogue.am), ("nfm", analogue.nfm), ("usb", analogue.ssb)]:
        rng = np.random.default_rng(2)
        x = generate(rng, 2)
        if mode == "usb" and np.angle(np.vdot(x[:-1], x[1:])) < 0:
            x = x.conj()
        x += mix([], 0, 48000, 2, rng, noise_rms=0.05)
        folder = tmp_path / mode
        folder.mkdir(mode=0o700)
        write_scene(folder, "scene", x, CENTRE, 48000)
        args = [
            "harvest",
            "--retain",
            "--data",
            str(folder),
            "--channel",
            f"{CENTRE}:15000:listen-{mode}",
            str(folder / "scene.sigmf-meta"),
        ]
        assert main(args) == 0
        with closing(sqlite3.connect(folder / "harvest.db")) as db:
            [(mp3,)] = db.execute("select mp3 from calls").fetchall()
            audio = subprocess.run(
                ["ffmpeg", "-v", "error", "-xerror", "-i", mp3, "-f", "s16le", "-"],
                capture_output=True,
                check=True,
                timeout=10,
            )
            assert len(audio.stdout) > 8000


def test_cross_width_broadcast(tmp_path: Path) -> None:
    meta, reader = record(
        tmp_path,
        [Placement(generators()["wfm"], CENTRE, 28)],
        seconds=1.25,
        centre_hz=CENTRE,
        rate_hz=500000,
    )
    reader.close()
    name = str((tmp_path / meta.file).with_suffix(".sigmf-meta"))
    other = CENTRE + 170000
    options = [
        f"{CENTRE - 10000}:15000:observe",
        f"{CENTRE}:180000:broadcast-fm",
        f"{other}:15000:observe",
    ]
    for reverse in (False, True):
        folder = tmp_path / str(reverse)
        assert (
            main(
                [
                    "harvest",
                    "--data",
                    str(folder),
                    "--retain",
                    "--cache-type",
                    "observe",
                    "--cache-mb",
                    "5",
                    name,
                    *[arg for c in sorted(options, reverse=reverse) for arg in ("--channel", c)],
                ]
            )
            == 0
        )
        with closing(sqlite3.connect(folder / "harvest.db")) as db:
            assert db.execute(
                "select distinct frequency_hz from observations order by 1"
            ).fetchall() == [(CENTRE,), (other,)]
            assert db.execute("select hz from intervals").fetchall() == [(other,)]
            assert len(list((folder / "intervals").glob("*.sigmf-data.zst"))) == 1


def test_declared_service_and_neighbour(tmp_path: Path) -> None:
    # Prior wide scans can recognise services outside the channel detectors.
    from itertools import permutations

    from airsweeper.harvest import parse, store
    from airsweeper.harvest.decode import scan

    meta, reader = record(tmp_path, [], seconds=0.15, centre_hz=CENTRE, rate_hz=500000)
    reader.close()
    name = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    neighbour = CENTRE + 170000
    for protocol in ("wfm", "dab", "gsm", "umts", "lte", "nr"):
        folder = tmp_path / protocol
        service = f"{CENTRE}:180000:metadata-{protocol}"
        inside = f"{CENTRE - 10000}:15000:observe"
        separate = f"{neighbour}:15000:observe"
        with store.connect(folder, {}) as (db, ident):
            for order in permutations((service, inside, separate)):
                job = store.claim(db, name, parse(order), 0, False, True, folder, True, False)
                assert job
                result = scan(job, None)
                assert not result[1]
                store.finish(db, ident, job, *result)
                assert [
                    r[0]
                    for r in db.execute("select distinct frequency_hz from observations order by 1")
                ] == [CENTRE, neighbour]
                assert [r[0] for r in db.execute("select hz from intervals")] == [neighbour]
                assert db.execute("select count(*) from calls").fetchone()[0] == 0
            assert store.cached(db, name, parse([inside]), folder, True) is None
            assert not (folder / "audio").exists()


def test_two_workers_resume_cannot_publish_protected_audio(tmp_path: Path) -> None:
    import numpy as np

    from airsweeper.synth import analogue
    from airsweeper.synth.scene import write_scene

    paths = []
    for seed in (1, 2):
        rng = np.random.default_rng(seed)
        iq = analogue.nfm(rng, 2)
        meta = write_scene(tmp_path, f"signal{seed}", iq, CENTRE, 48000)
        paths.append(str((tmp_path / meta.file).with_suffix(".sigmf-meta")))
    base = ["harvest", "--retain", "--data", str(tmp_path), "--jobs", "2", *paths]
    assert main([*base, "--channel", f"{CENTRE}:30000:metadata-dab"]) == 0
    args = [*base, "--channel", f"{CENTRE}:15000:listen-nfm"]
    assert main(args) == 0
    assert main([*args, "--repeat"]) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert (
            db.execute(
                "select count(*) from result where state='skipped' and decoder='listen-nfm'"
            ).fetchone()[0]
            == 2
        )
        assert not db.execute("select count(*) from calls").fetchone()[0]
        assert not db.execute("select count(*) from intervals").fetchone()[0]
        assert db.execute("select distinct protocol from observations").fetchall() == [("dab",)]
    assert not (tmp_path / "audio").exists()
    assert not (tmp_path / "intervals").exists()


def test_backfill_continues_past_corrupt_recording(tmp_path: Path) -> None:
    import json

    paths = []
    for seed in (11, 12):
        meta, reader = record(
            tmp_path,
            [Placement(generators()["pocsag"], ACTIVE, 24)],
            seconds=4,
            centre_hz=CENTRE,
            rate_hz=200000,
            seed=seed,
            name=f"case{seed}",
        )
        reader.close()
        paths.append(str((tmp_path / meta.file).with_suffix(".sigmf-meta")))
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--retain",
                "--cache-type",
                "observe",
                "--cache-mb",
                "5",
                "--channel",
                f"{ACTIVE}:15000:observe",
                *paths,
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        first = db.execute("select cut from intervals order by path limit 1").fetchone()
        damaged = tmp_path / "intervals" / (json.loads(first[0])["name"] + ".sigmf-data.zst")
        saved = damaged.read_bytes()
        damaged.write_bytes(b"broken")
        args = [
            "backfill",
            "--data",
            str(tmp_path),
            "--kind",
            "signal",
            "--reader",
            "pocsag",
            "--apply",
        ]
        for attempt in (1, 2):
            assert main(args) == 1
            assert (
                db.execute(
                    "select count(distinct recording) from messages where passed"
                ).fetchone()[0]
                == 1
            )
            assert db.execute("select path,attempts from backfill_failures").fetchall() == [
                (paths[0], attempt)
            ]
            assert db.execute("select count(*) from replay_times").fetchone()[0] == 1
        damaged.write_bytes(saved)
        assert main(args) == 0
        assert (
            db.execute("select count(distinct recording) from messages where passed").fetchone()[0]
            == 2
        )
        assert db.execute("select count(*) from backfill_failures").fetchone()[0] == 0
        assert db.execute("select count(*) from replay_times").fetchone()[0] == 2


def test_index_only_and_bounded_cache(tmp_path: Path) -> None:
    import json

    meta, reader = record(tmp_path, [], seconds=6, centre_hz=CENTRE, rate_hz=500000)
    reader.close()
    name = str((tmp_path / meta.file).with_suffix(".sigmf-meta"))
    args = [
        "harvest",
        "--retain",
        "--data",
        str(tmp_path),
        "--channel",
        f"{CENTRE}:90000:observe",
        name,
    ]
    assert main(args) == 0
    folder = tmp_path / "intervals"
    assert not folder.exists()
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select count(*) from intervals").fetchone()[0] == 2
        assert main([*args, "--cache-type", "observe"]) == 2
        assert main([*args, "--cache-type", "other", "--cache-mb", "10"]) == 0
        assert not folder.exists()
        assert main([*args, "--cache-type", "observe", "--cache-mb", "5"]) == 0
        cuts = [json.loads(r[0]) for r in db.execute("select cut from intervals")]
        assert len(cuts) == 2 and sum(bool(c.get("sigmf")) for c in cuts) == 1
        assert 0 < sum(f.stat().st_size for f in folder.iterdir()) <= 5000000


def test_busy_plan_reads_stream_once(tmp_path: Path) -> None:
    from unittest.mock import patch

    from airsweeper.harvest import stream

    meta, reader = record(tmp_path, [], seconds=0.5, centre_hz=CENTRE, rate_hz=1000000)
    reader.close()
    name = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    targets = {stream.Tuning(CENTRE + k * 12500, 15000) for k in range(-25, 26)}
    with patch.object(stream, "sequential_blocks", wraps=stream.sequential_blocks) as source:
        actual = {tune for _, tune, _, _ in stream.windows(name, meta, targets)}
        assert actual == targets and source.call_count == 1


def test_changed_original_is_not_accepted(tmp_path: Path) -> None:
    import os

    paths = []
    files = []
    for seed in (1, 2):
        meta, reader = record(
            tmp_path,
            [Placement(generators()["pocsag"], ACTIVE, 24)],
            seconds=4,
            centre_hz=CENTRE,
            rate_hz=200000,
            name=f"case{seed}",
            seed=seed,
        )
        reader.close()
        data = tmp_path / meta.file
        files.append(data)
        paths.append(str(data.with_suffix(".sigmf-meta")))
    assert (
        main(
            [
                "harvest",
                "--retain",
                "--data",
                str(tmp_path),
                "--channel",
                f"{ACTIVE}:15000:observe",
                *paths,
            ]
        )
        == 0
    )
    info = files[0].stat()
    files[0].write_bytes(files[1].read_bytes())
    os.utime(files[0], ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
    args = [
        "backfill",
        "--data",
        str(tmp_path),
        "--kind",
        "signal",
        "--reader",
        "pocsag",
        "--apply",
        "--read-from",
        "original",
    ]
    assert main(args) == 1
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select distinct path from backfill_failures").fetchall() == [(paths[0],)]
        assert db.execute(
            "select distinct path from interval_work where decoder='pocsag'"
        ).fetchall() == [(paths[1],)]


def test_standalone_packet_modules(monkeypatch) -> None:
    import sys
    from types import ModuleType
    from unittest.mock import patch

    from airsweeper.harvest import decode

    stub = ModuleType("airsweeper.listen_pulses")
    vars(stub)["MODES"] = ("repeated-ppm",)
    monkeypatch.setitem(sys.modules, stub.__name__, stub)
    with patch.object(decode.listen_fields, "PACKET_READERS", {}, create=True):
        assert decode.packet_modules()["repeated-ppm"] == "listen_pulses"


def test_digital_signalling_modes() -> None:
    from airsweeper.harvest import parse

    modes = (
        "fusion-data",
        "tetra-bsch",
        "m17-data",
        "dstar-data",
        "nxdn-data",
        "dpmr-data",
        "edacs",
        "p25-data",
        "smartnet",
    )
    for mode in modes:
        assert parse([f"{ACTIVE}:15000:listen-{mode}"])[0].decoder == "listen-" + mode


def test_backfill_cannot_reopen_protected_passband(tmp_path: Path) -> None:
    meta, reader = record(tmp_path, [], seconds=0.6, centre_hz=CENTRE, rate_hz=200000)
    reader.close()
    path = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    args = [
        "harvest",
        "--data",
        str(tmp_path),
        "--retain",
        "--channel",
        f"{CENTRE}:15000:observe",
        str(path),
    ]
    assert main(args) == 0
    later = ["backfill", "--data", str(tmp_path), "--kind", "signal", "--apply", "--reader"]
    assert main([*later, "metadata-dab"]) == 0
    assert main([*later, "listen-am"]) == 1
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute("select count(*) from metadata_only").fetchone()[0] == 1
        assert db.execute("select count(*) from intervals").fetchone()[0] == 0
        assert db.execute("select count(*) from calls").fetchone()[0] == 0
    assert not (tmp_path / "audio").exists()


def test_index_ends_at_original_sample(tmp_path: Path) -> None:
    import numpy as np

    from airsweeper.synth.scene import write_scene

    # At 25 kS/s the last 48 kS/s input sample cannot be represented exactly.
    meta = write_scene(tmp_path, "partial", np.ones(24001, dtype=np.complex64), CENTRE, 48000)
    name = str((tmp_path / meta.file).with_suffix(".sigmf-meta"))
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--retain",
                "--channel",
                f"{CENTRE}:12500:observe",
                name,
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        last = db.execute("select json_extract(cut,'$.stop') from intervals").fetchone()[0]
        assert round(last * meta.rate_hz) == meta.samples


def test_listen_reader_coverage() -> None:
    from airsweeper import listen, listen_readers
    from airsweeper.harvest import parse
    from airsweeper.harvest.amateur import AMATEUR
    from airsweeper.harvest.decode import AUDIO, SIGNALLING

    # One harvest name per reader, even where listen accepts multiple aliases.
    for mode in set(listen_readers.PACKET_READERS) | set(listen.DATA_MODES):
        if mode in SIGNALLING | AMATEUR:
            reader = "listen-" + mode
        elif mode in {"telemetry-4fsk", "mpt"}:
            reader = mode
        else:
            reader = "packet-" + ("dmr" if mode == "dmr-data" else mode)
        assert parse([f"{ACTIVE}:15000:{reader}"])[0].decoder == reader
    assert set(listen.MODES) <= AUDIO
    assert "broadcast-fm" not in AUDIO


def test_old_build_cannot_select_replaced_capture(tmp_path: Path, capsys) -> None:
    from unittest.mock import patch

    from airsweeper.harvest import backfill, parse, store
    from airsweeper.harvest.decode import scan

    name = tmp_path / "scene.sigmf-meta"
    plan = parse([f"{ACTIVE}:15000:observe"])
    with store.connect(tmp_path, {}) as (db, ident):
        for seed in (1, 2):
            _, reader = record(tmp_path, [], seconds=1, centre_hz=CENTRE, rate_hz=200000, seed=seed)
            reader.close()
            job = store.claim(db, name, plan, 0, False, True, tmp_path, True, False)
            assert job
            store.finish(db, ident, job, *scan(job, None))
            if seed == 1:
                db.execute(
                    "update observations set fields=json_set(fields,'$.decoder_version','earlier')"
                )
                db.commit()
        assert db.execute("select count(distinct recording) from observations").fetchone()[0] == 2
    args = [
        "backfill",
        "--data",
        str(tmp_path),
        "--reader",
        "pocsag",
        "--kind",
        "signal",
        "--apply",
    ]
    with patch.object(backfill, "scan", wraps=scan) as decode:
        assert main([*args, "--version", "earlier"]) == 1
        decode.assert_not_called()
    assert "original no longer available" in capsys.readouterr().out
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert not db.execute("select 1 from interval_work where decoder='pocsag'").fetchone()
    # The current generation is still eligible when selected alongside the old one.
    assert main(args) == 1
    assert "1 outstanding cuts" in capsys.readouterr().out
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert (
            db.execute("select count(*) from interval_work where decoder='pocsag'").fetchone()[0]
            == 1
        )


def test_harvest_refuses_older_schema_before_migration(tmp_path: Path, capsys) -> None:
    file = tmp_path / "harvest.db"
    with closing(sqlite3.connect(file)) as db:
        db.execute("create table legacy(id integer)")
        db.execute("pragma user_version=1")
    file.chmod(0o600)
    original = file.read_bytes()
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--channel",
                f"{ACTIVE}:15000:observe",
                "--retain",
                "test.sigmf-meta",
            ]
        )
        != 0
    )
    assert "new harvest database" in capsys.readouterr().err
    assert file.read_bytes() == original


def test_harvest_blocks_mixed_builds_before_claim(tmp_path: Path, capsys) -> None:
    meta, reader = record(tmp_path, [], seconds=1, centre_hz=CENTRE, rate_hz=200000)
    reader.close()
    path = str((tmp_path / meta.file).with_suffix(".sigmf-meta"))
    args = [
        "harvest",
        "--data",
        str(tmp_path),
        "--retain",
        "--channel",
        f"{ACTIVE}:15000:observe",
        path,
    ]
    assert main(args) == 0
    assert main(args) == 0
    file = tmp_path / "harvest.db"
    with closing(sqlite3.connect(file)) as db:
        db.execute("update observations set fields=json_set(fields,'$.decoder_version','earlier')")
        db.commit()
        before = db.execute("select count(*) from runs").fetchone()
    assert main([*args, "--repeat"]) != 0
    assert "different reader build" in capsys.readouterr().err
    with closing(sqlite3.connect(file)) as db:
        assert before == db.execute("select count(*) from runs").fetchone()
        assert db.execute("select attempts from work").fetchone()[0] == 1
    # Only an explicit backfill may upgrade selected windows.
    assert (
        main(
            [
                "backfill",
                "--data",
                str(tmp_path),
                "--kind",
                "signal",
                "--reader",
                "pocsag",
                "--apply",
            ]
        )
        == 0
    )


def test_combined_voice_build_tracks_data_reader() -> None:
    from unittest.mock import patch

    from airsweeper.harvest.decode import build

    read = Path.read_bytes

    def changed(path):
        data = read(path)
        return data + b" " if path.name == "listen_dmr.py" else data

    try:
        for mode in ("listen-auto", "listen-dmr"):
            old = build(mode)
            build.cache_clear()
            with patch.object(Path, "read_bytes", changed):
                assert build(mode) != old
            build.cache_clear()
    finally:
        build.cache_clear()


def test_page_keys_are_independent_of_decoder_order(tmp_path: Path) -> None:
    from unittest.mock import patch

    from airsweeper import listen_store
    from airsweeper.harvest import events
    from airsweeper.harvest.stream import Tuning, windows

    meta, reader = record(tmp_path, [], seconds=1, centre_hz=CENTRE, rate_hz=200000)
    reader.close()
    name = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    _, _, channel, _ = next(windows(name, meta, {Tuning(ACTIVE, 15000)}))

    def keys(items):
        rows = [
            (0.2, "BCH", {"text": t, "time_window_s": 0.5, "time_basis": "address"}) for t in items
        ]
        with patch.object(events, "read_checks", return_value=(rows, (4, 0))):
            result, _ = events.packets(meta, channel, "packet-pocsag", True)
        assert all(r["time_basis"] == "address" and r["sample_offset"] == 40000 for _, r in result)
        return [r["event_index"] for _, r in result]

    first = keys(["one", "one", "two"])
    assert first[0] == listen_store.page_identity({"text": "one"}) + ":0"
    assert first[0] != first[1]
    assert keys(["two", "one", "one"]) == [first[2], first[0], first[1]]


def test_navigation_replay_warms_only_the_selected_capture(tmp_path: Path, capsys) -> None:
    from unittest.mock import patch

    from airsweeper import listen_nav_ident
    from airsweeper.harvest import backfill, events

    meta, reader = record(tmp_path, [], seconds=13, centre_hz=CENTRE, rate_hz=200_000)
    reader.close()
    name = str((tmp_path / meta.file).with_suffix(".sigmf-meta"))
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--retain",
                "--channel",
                f"{ACTIVE}:60000:observe",
                name,
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        intervals = db.execute(
            "select sample_offset from intervals order by sample_offset"
        ).fetchall()
    assert len(intervals) == 4
    target = intervals[-1][0]
    actual = []

    def collect(meta, channel, decoder, retain, **kwargs):
        actual.append(round(channel.times[0].start * meta.rate_hz))
        return [
            (
                "observations",
                dict(events.stamp(meta, channel, "nav-ident", decoder), duration_s=0.1, facts={}),
            )
        ], None

    def latest(db, args):
        return [r for r in original(db, args) if r[2] == target]

    original = backfill.inventory
    with (
        patch.object(listen_nav_ident, "HISTORY_SECONDS", 6, create=True),
        patch.object(backfill, "inventory", latest),
        patch.object(events, "packets", side_effect=collect),
    ):
        args = [
            "backfill",
            "--data",
            str(tmp_path),
            "--kind",
            "signal",
            "--decoder",
            "observe",
            "--reader",
            "packet-nav-ident",
            "--apply",
        ]
        assert main(args) == 0
        assert "1 outstanding cuts" in capsys.readouterr().out
        assert actual == [x[0] for x in intervals[-3:]]
        assert main(args) == 0
        assert "0 outstanding cuts" in capsys.readouterr().out
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute(
            "select first from interval_work where decoder='packet-nav-ident'"
        ).fetchall() == [(target,)]
        assert db.execute(
            "select sample_offset from observations where protocol='nav-ident'"
        ).fetchall() == [(target,)]


def test_utc_slot_context_and_gap(tmp_path: Path) -> None:
    import numpy as np

    from airsweeper.harvest import amateur
    from airsweeper.harvest.stream import Tuning, windows
    from airsweeper.sigmf import read_meta
    from airsweeper.synth.scene import write_scene

    path = tmp_path / "slot.sigmf-meta"
    write_scene(tmp_path, "slot", np.zeros(135 * 12000, "complex64"), CENTRE, 12000)
    meta = read_meta(path, sequential=True)
    tune = Tuning(CENTRE, 8000)
    parts = list(windows(path, meta, {tune}))
    assert len(parts) == 3
    extended = list(amateur.extended(parts, {tune: 120}))
    _, channel = extended[0]
    assert channel.seconds == 135
    full = amateur.slots(channel, "2026-01-01T00:00:00+00:00", "wspr", 60)
    assert full and full.seconds == 120
    ft = amateur.slots(channel, "2026-01-01T00:00:01+00:00", "ft8", 60)
    assert ft and ft.times[0].start == 14 and ft.seconds == 60
    fst = amateur.slots(channel, "2026-01-01T00:00:01+00:00", "fst4", 60)
    assert fst and fst.times[0].start == 59 and fst.seconds == 60
    js = amateur.slots(channel, "2026-01-01T00:00:01+00:00", "js8-slow", 60)
    assert js and js.times[0].start == 29 and js.seconds == 60
    assert not amateur.slots(parts[0][2], meta.start, "wspr", 60)
    broken = list(amateur.extended([parts[0], parts[2]], {tune: 120}))
    assert broken[0][1].seconds == 60


def test_image_only_published_after_service_check(tmp_path: Path) -> None:
    _check_picture(tmp_path, "sstv", 48000, False)


def test_checked_preview_uses_registered_rate(tmp_path: Path) -> None:
    _check_picture(tmp_path, "datv-dvbs-125", 250000, True)


def _check_picture(tmp_path: Path, profile: str, rate: int, checked: bool) -> None:
    import hashlib
    import json
    from unittest.mock import patch

    from airsweeper import listen, listen_devices
    from airsweeper.harvest import EXTRA, decode, parse, store

    name = "listen-" + profile
    hz = 437000000 if checked else 144500000
    blob = b"P6\n1 1\n255\n" + bytes(3)
    digest = hashlib.sha256(blob).hexdigest()
    filename = digest + ".ppm"
    meta, reader = record(tmp_path, [], seconds=1, centre_hz=hz - 31000, rate_hz=1000000)
    reader.close()
    path = (tmp_path / meta.file).with_suffix(".sigmf-meta")

    def fake(cut, hz, iq, mode, *, work):
        assert len(iq) == rate
        (work / filename).write_bytes(blob)
        row = {
            "frequency_hz": hz,
            "mode": mode,
            "utc": cut.start.isoformat(),
            "sample_offset": cut.first,
            "decoded": {"file": filename, "sha256": digest},
            "passed": checked,
            "decoder": "listen_amateur",
            "decoder_version": "1",
            "check": "test header" if checked else None,
        }
        return listen.Batch(messages=[row]) if checked else listen.Batch(observations=[row])

    with (
        patch.dict(listen_devices.DEVICES, {profile: ("amateur", rate)}),
        patch.object(listen, "decode_channel", side_effect=fake),
        patch("airsweeper.harvest.EXTRA", EXTRA | {name}),
        patch.object(decode, "EXTRA", decode.EXTRA | {name}),
    ):
        for protected in (False, True):
            dest = tmp_path / str(protected)
            requested = [f"{hz}:{150000 if checked else 15000}:{name}:detector"]
            if protected:
                requested.append(f"{hz}:18000:metadata-wfm")
            with store.connect(dest, {}) as (db, ident):
                work = store.claim(db, path, parse(requested), 0, False, False, dest, True, False)
                assert work
                output = decode.scan(work, None)
                assert not output[1]
                store.finish(db, ident, work, *output)
                table = "messages" if checked else "observations"
                rows = db.execute(
                    f"select fields from {table} where protocol=?", (profile,)
                ).fetchall()
                picture = dest / "audio" / filename
                if protected:
                    assert not rows and not picture.exists()
                else:
                    assert len(rows) == 1 and picture.read_bytes() == blob
                    assert json.loads(rows[0][0])["decoded"]["sha256"] == digest


def test_frame_end_owns_crossing_packet_and_replay(tmp_path: Path) -> None:
    from argparse import Namespace
    from unittest.mock import patch

    import numpy as np

    from airsweeper.harvest import EXTRA, backfill, decode, parse, store
    from airsweeper.synth.scene import write_scene

    rate = 12000
    CENTRE = 144800000
    write_scene(tmp_path, "frames", np.zeros(138 * rate, "complex64"), CENTRE, rate)
    source = tmp_path / "frames.sigmf-meta"
    name = "listen-packet-300"
    calls = []

    def receiver(meta, channel, mode, staging, path):
        start, stop = channel.times[0].start, channel.times[-1].stop
        calls.append((start, stop))
        for end in (59.5, 60, 61, 120):
            if start <= end - 55 and stop >= end + 1:
                yield (
                    "messages",
                    {
                        "sample_offset": round(end * rate),
                        "passed": True,
                        "check": "test",
                        "frequency_hz": CENTRE,
                        "mode": mode,
                        "utc": meta.start,
                        "decoded": {},
                    },
                )

    with (
        patch("airsweeper.harvest.EXTRA", EXTRA | {name}),
        patch.object(decode, "EXTRA", EXTRA | {name}),
        patch.object(decode.events, "voice", side_effect=receiver),
        store.connect(tmp_path, {}) as (db, ident),
    ):
        requests = parse([f"{CENTRE}:8000:{name}:detector"])
        job = store.claim(db, source, requests, 0, False, True, tmp_path, True, False)
        assert job
        output = decode.scan(job, None)
        assert not output[1]
        got = [
            (m, item["sample_offset"] / rate)
            for (_, m), r in output[0].items()
            for k, item in r.output
            if k == "messages"
        ]
        assert got == [(0, 59.5), (1, 60), (1, 61), (2, 120)]
        store.finish(db, ident, job, *output)
        calls.clear()
        import json
        from dataclasses import replace

        cut = json.loads(
            db.execute("select cut from intervals where sample_offset=?", (60 * rate,)).fetchone()[
                0
            ]
        )
        args = Namespace(reader=name, read_from="original", slices=None)
        assert backfill.locate(args, tmp_path, backfill.Plan(), str(source), job.meta, cut)
        replay = backfill.history(replace(job, saved=(cut,)), db, args, backfill.Plan())
        assert replay
        rows, errors, *_ = decode.scan(replay, None)
        assert not errors
        assert calls == [(0, 121)]
        assert [
            item["sample_offset"] / rate
            for r in rows.values()
            for k, item in r.output
            if k == "messages"
        ] == [60, 61]


@pytest.mark.parametrize("duration", [0.0, 0.5])
def test_dmr_encrypted_keeps_only_call_metadata(tmp_path: Path, duration: float) -> None:
    import json
    from unittest.mock import patch

    from airsweeper import listen
    from airsweeper.harvest import decode, parse, store

    meta, reader = record(tmp_path, [], seconds=1, centre_hz=CENTRE, rate_hz=200000)
    reader.close()
    path = (tmp_path / meta.file).with_suffix(".sigmf-meta")

    def fake(cut, hz, iq, mode, *, work, codec):
        row = {
            "utc": cut.start.isoformat(),
            "frequency_hz": hz,
            "mode": "dmr",
            "status": "encrypted-skip",
            "seconds": duration,
            "slot": 1,
            "encrypted": True,
            "file": "",
        }
        if mode == "auto":
            # Even a stray staged file cannot override the reader's verdict.
            row.update(file="unconfirmed.mp3")
            (work / row["file"]).write_bytes(b"unverified")
        return listen.Batch(calls=[row])

    with patch.object(listen, "decode_channel", side_effect=fake):
        for mode in ("dmr", "auto"):
            dest = tmp_path / mode
            with store.connect(dest, {}) as (db, ident):
                name = "listen-" + mode
                plan = parse([f"{ACTIVE}:15000:{name}"])
                job = store.claim(
                    db, path, plan, 0, False, False, dest, True, False, (name,), 1000000
                )
                assert job
                result = decode.scan(job, None)
                assert not result[1]
                store.finish(db, ident, job, *result)
                status, audio, fields = db.execute("select status,mp3,fields from calls").fetchone()
                assert status == "encrypted-skip" and audio is None
                assert json.loads(fields)["encrypted"]
                assert not list((dest / "audio").glob("*.mp3"))
                assert not list((dest / "intervals").glob("*.sigmf-data.zst"))


@pytest.fixture
def call_codec(monkeypatch):
    """Always check joined PCM, and exercise the real encoder wherever installed."""
    import shutil
    import subprocess
    import wave

    from airsweeper import listen

    enabled = bool(shutil.which("ffmpeg"))
    if not enabled:

        def passthrough(folder, call, when, hz, mode, codec, number):
            assert codec == "mp3"
            return call.wav.name

        monkeypatch.setattr(listen, "_encode", passthrough)

    def frames(file):
        if not enabled:
            with wave.open(str(file), "rb") as stream:
                return stream.getnframes()
        audio = subprocess.run(
            ["ffmpeg", "-v", "error", "-xerror", "-i", str(file), "-f", "s16le", "-"],
            capture_output=True,
            check=True,
            timeout=30,
        )
        return len(audio.stdout) // 2

    return frames


def test_split_dmr_uses_guarded_original_and_owns_onset(tmp_path: Path, call_codec) -> None:
    from unittest.mock import patch

    import numpy as np

    from airsweeper import listen
    from airsweeper.harvest import decode, parse, store
    from airsweeper.synth.scene import write_scene

    rate = 12000
    write_scene(tmp_path, "voice", np.zeros(76 * rate, "complex64"), CENTRE, rate)
    source = tmp_path / "voice.sigmf-meta"
    seen = []

    def receiver(cut, hz, iq, mode, *, work, codec):
        seen.append((cut.first // rate, cut.stop // rate))
        name = "voice.wav"
        _silence(work / name, 6)
        return listen.Batch(
            calls=[
                {
                    "sample_offset": 59 * rate,
                    "mode": "dmr",
                    "frequency_hz": hz,
                    "encrypted": None,
                    "slot": 1,
                    "status": "audio",
                    "seconds": 6,
                    "utc": cut.start.isoformat(),
                    "file": name,
                }
            ]
        )

    with (
        patch.object(listen, "decode_channel", side_effect=receiver),
        store.connect(tmp_path, {}) as (db, ident),
    ):
        job = store.claim(
            db, source, parse([f"{CENTRE}:8000:listen-dmr"]), 0, False, False, tmp_path, True, False
        )
        assert job
        result = decode.scan(job, None)
        assert not result[1]
        assert seen == [(0, 61), (59, 76)]
        store.finish(db, ident, job, *result)
        assert (
            db.execute("select json_type(fields,'$.encrypted') from calls").fetchone()[0] == "null"
        )
        assert [tuple(row) for row in db.execute("select status,sample_offset from calls")] == [
            ("audio", 59 * rate)
        ]
        assert len(list((tmp_path / "audio").glob("*.mp3"))) == 1


@pytest.mark.parametrize(
    "family",
    ["nxdn48", "nxdn96", "dpmr", "dstar", "fusion", "p25", "p25p2", "tetra", "nfm", "m17", "x2"],
)
def test_voice_crossing_minute_keeps_whole_call_once(
    tmp_path: Path, family: str, call_codec
) -> None:
    """Mock the codec output boundary, including future auto-selected families."""
    from datetime import timedelta
    from unittest.mock import patch

    import numpy as np

    from airsweeper import listen
    from airsweeper.harvest import decode, parse, store
    from airsweeper.synth.scene import write_scene

    rate = 12000
    write_scene(tmp_path, "calls", np.zeros(76 * rate, "complex64"), CENTRE, rate)
    source = tmp_path / "calls.sigmf-meta"

    def receive(cut, hz, iq, mode, *, work, codec):
        first = max(cut.first, 59 * rate)
        end = min(cut.stop, 65 * rate)
        if first >= end:
            return listen.Batch()
        seconds = (end - first) / rate
        _silence(work / "call.wav", seconds)
        return listen.Batch(
            calls=[
                {
                    "sample_offset": first,
                    "mode": family,
                    "frequency_hz": hz,
                    "status": "audio",
                    "seconds": seconds,
                    "file": "call.wav",
                    "utc": (cut.start + timedelta(seconds=(first - cut.first) / rate)).isoformat(),
                }
            ]
        )

    # TETRA currently has a signalling reader only. Exercise automatic
    # handling without advertising an explicit unsupported voice reader.
    modes = ["auto"]
    if family != "tetra":
        modes.append(
            {"p25": "p25-1", "p25p2": "p25-2", "fusion": "ysf", "x2": "x2-tdma"}.get(family, family)
        )
    from airsweeper.harvest.stream import Filter

    with patch.object(listen, "decode_channel", new=receive):
        for mode in modes:
            outputs = []
            for step in (80, 4 if mode == "nfm" else 60):
                folder = tmp_path / mode / str(step)
                with (
                    patch.object(Filter, "seconds", step),
                    store.connect(folder, {}) as (db, ident),
                ):
                    plan = parse([f"{CENTRE}:8000:listen-{mode}"])
                    job = store.claim(db, source, plan, 0, False, False, folder, True, False)
                    assert job
                    result = decode.scan(job, None)
                    assert not result[1]
                    assert [
                        (item["sample_offset"], item["seconds"])
                        for row in result[0].values()
                        for kind, item in row.output
                        if kind == "calls"
                    ] == [(59 * rate, 6)]
                    store.finish(db, ident, job, *result)
                    assert db.execute("select count(*) from calls").fetchone()[0] == 1
                    (audio,) = (folder / "audio").glob("*.mp3")
                    outputs.append(call_codec(audio))
            assert outputs[0] == outputs[1] > 0


def _silence(path: Path, seconds: float) -> None:
    import wave

    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", ""))
        audio.writeframes(bytes(round(seconds * 8000) * 2))


@pytest.mark.parametrize("mode", ["nfm", "nxdn48"])
@pytest.mark.parametrize("length", [6, 90, 400])
@pytest.mark.parametrize("core", [4, 60])
def test_call_matches_whole_and_restart(
    tmp_path: Path, mode: str, length: int, core: int, call_codec
) -> None:
    from datetime import timedelta
    from unittest.mock import patch

    import numpy as np

    from airsweeper import listen
    from airsweeper.harvest import decode, parse, store
    from airsweeper.harvest.stream import Filter
    from airsweeper.synth.scene import write_scene

    rate = 12000
    onset = 59
    duration = onset + length + 2
    write_scene(tmp_path, "continuous", np.zeros(duration * rate, "complex64"), CENTRE, rate)
    path = tmp_path / "continuous.sigmf-meta"
    plan = parse([f"{CENTRE}:8000:listen-{mode}"])

    reads = []

    def reader(cut, hz, iq, mode, *, work, codec="mp3"):
        reads.append((cut.first, cut.stop))
        first = max(cut.first, onset * rate)
        end = min(cut.stop, (onset + length) * rate)
        if first >= end:
            return listen.Batch()
        seconds = (end - first) / rate
        filename = "clip." + codec
        _silence(work / filename, seconds)
        return listen.Batch(
            calls=[
                {
                    "sample_offset": first,
                    "frequency_hz": hz,
                    "mode": mode,
                    "status": "audio",
                    "utc": (cut.start + timedelta(seconds=(first - cut.first) / rate)).isoformat(),
                    "seconds": seconds,
                    "file": filename,
                }
            ]
        )

    def run(name, step, interrupt):
        from dataclasses import replace

        reads.clear()
        dest = tmp_path / name
        with store.connect(dest, {}) as (db, ident), patch.object(Filter, "seconds", step):
            job = store.claim(db, path, plan, 0, False, False, dest, True, False)
            assert job
            if interrupt:
                job = replace(job, checkpoint=True)
                from airsweeper.harvest.calls import Calls

                original = Calls.feed

                def partial(self, batch, first, stop):
                    output = original(self, batch, first, stop)
                    if self.open:
                        raise KeyboardInterrupt
                    return output

                with patch.object(Calls, "feed", new=partial), pytest.raises(KeyboardInterrupt):
                    decode.scan(job, None)
                assert db.execute("select count(*) from calls").fetchone()[0] == 0
                assert not list((dest / "audio").glob("*.mp3"))
                job = store.claim(db, path, plan, 0, False, False, dest, True, False)
                assert job
                job = replace(job, checkpoint=True)
            result = decode.scan(job, None)
            assert not result[1]
            assert len(reads) == len(set(reads))

            calls = [
                (r["sample_offset"], r["seconds"])
                for row in result[0].values()
                for kind, r in row.output
                if kind == "calls"
            ]
            store.finish(db, ident, job, *result)
            assert db.execute("select count(*) from calls").fetchone()[0] == 1
            assert store.claim(db, path, plan, 0, False, False, dest, True, False) is None
            if interrupt:
                assert not any((dest / ".unfinished").iterdir())
            (file,) = (dest / "audio").glob("*.mp3")
            return calls, call_codec(file)

    with patch.object(listen, "decode_channel", new=reader):
        expected = run("whole", duration + 1, False)
        assert expected[0] == [(onset * rate, length)]
        # One MPEG-2.5 Layer III frame at 8 kHz spans 576 PCM samples.
        assert abs(expected[1] - length * 8000) <= 576
        assert run("window", core, False) == expected
        assert run("restart", core, True) == expected


def test_call_identity_gap_limit_and_late_privacy(tmp_path: Path, call_codec) -> None:
    from unittest.mock import patch

    from airsweeper.harvest.calls import RATE, Calls

    meta, reader = record(tmp_path, [], seconds=0.1, centre_hz=CENTRE, rate_hz=48000)
    reader.close()
    audio = tmp_path / "audio"
    audio.mkdir()
    _silence(audio / "test.wav", 5)

    def event(t, seconds=1, slot=1, **kw):
        return "calls", dict(
            {
                "sample_offset": round(t * meta.rate_hz),
                "frequency_hz": CENTRE,
                "mode": "dmr",
                "slot": slot,
                "seconds": seconds,
                "file": "test.wav",
            },
            **kw,
        )

    calls = Calls(meta, tmp_path)
    rate = meta.rate_hz
    with patch("airsweeper.harvest.calls.MAX_SAMPLES", 2 * RATE):
        first = calls.feed([event(0, 5)], 0, 5 * rate)
        assert [(v["sample_offset"], v["seconds"]) for _, v in first] == [
            (0, 2),
            (2 * rate, 2),
            (4 * rate, 1),
        ]
        assert [v.get("previous_part_sample") for _, v in first] == [None, 0, 2 * rate]
    calls.finish()
    assert all(v["file"].endswith(".mp3") for _, v in first)
    second = calls.feed([event(6), event(6, slot=2), event(7.2, 0.8)], 6 * rate, 8 * rate)
    assert len(second) == 3
    # A second read covering the SAME onset now supplies an explicit encryption bit.
    calls.feed(
        [event(7.2, 1.8, encrypted=True, status="encrypted-skip", file="")],
        8 * rate,
        9 * rate,
    )
    calls.finish()
    assert second[-1][1]["encrypted"] is True
    assert second[-1][1]["status"] == "encrypted-skip"
    assert not second[-1][1]["file"]
    assert second[-1][1]["seconds"] == 1.8
    assert len(list(audio.glob("*.mp3"))) == 5


@pytest.mark.parametrize("clear", [False, None])
@pytest.mark.parametrize("reverse", [False, True])
def test_adjacent_encryption_change_preserves_audio(tmp_path, call_codec, clear, reverse):
    from airsweeper.harvest.calls import Calls

    meta, reader = record(tmp_path, [], seconds=0.1, centre_hz=CENTRE, rate_hz=48000)
    reader.close()
    audio = tmp_path / "audio"
    audio.mkdir()
    _silence(audio / "fragment.wav", 1)
    calls = Calls(meta, tmp_path)
    sequence = [True, clear] if reverse else [clear, True]
    output = []
    for i, encrypted in enumerate(sequence):
        onset = i * meta.rate_hz
        row = {
            "sample_offset": onset,
            "frequency_hz": CENTRE,
            "mode": "dmr",
            "slot": 1,
            "encrypted": encrypted,
            "seconds": 1,
            "file": "" if encrypted else "fragment.wav",
        }
        output.extend(calls.feed([("calls", row)], onset, onset + meta.rate_hz))
    calls.finish()
    assert [(v["sample_offset"], v["seconds"], v["encrypted"]) for _, v in output] == [
        (i * meta.rate_hz, 1, encrypted) for i, encrypted in enumerate(sequence)
    ]
    for _, row in output:
        if row["encrypted"]:
            assert row["status"] == "encrypted-skip"
            assert not row["file"]
        else:
            assert (audio / row["file"]).is_file()
    assert len(list(audio.glob("*.mp3"))) == 1


@pytest.mark.parametrize("length", [6, 90])
@pytest.mark.parametrize("step", [60, 4])
def test_voice_replay_follows_owned_start(
    tmp_path: Path, length: int, step: int, call_codec
) -> None:
    import json
    from argparse import Namespace
    from dataclasses import replace
    from datetime import timedelta
    from unittest.mock import patch

    import numpy as np

    from airsweeper import listen
    from airsweeper.harvest import backfill, decode, parse, store
    from airsweeper.harvest.stream import Filter
    from airsweeper.synth.scene import write_scene

    rate = 12000
    write_scene(tmp_path, "audio", np.zeros(172 * rate, "complex64"), CENTRE, rate)
    source = tmp_path / "audio.sigmf-meta"
    name = "listen-nfm"
    starts = [(59, length), (159, 13)]
    acquisitions = []

    def receiver(cut, hz, iq, mode, *, work, codec):
        acquisitions.append((cut.first / rate, cut.stop / rate))
        batch = listen.Batch()
        for at, span in starts:
            first = max(cut.first, at * rate)
            stop = min(cut.stop, (at + span) * rate)
            if first >= stop:
                continue
            seconds = (stop - first) / rate
            file = f"call-{at}.wav"
            _silence(work / file, seconds)
            batch.calls.append(
                {
                    "sample_offset": first,
                    "mode": mode,
                    "frequency_hz": hz,
                    "status": "audio",
                    "seconds": seconds,
                    "file": file,
                    "utc": (cut.start + timedelta(seconds=(first - cut.first) / rate)).isoformat(),
                }
            )
        return batch

    with (
        patch.object(listen, "decode_channel", new=receiver),
        patch.object(Filter, "seconds", step),
        patch("airsweeper.harvest.amateur.RESIDENT_LIMIT", 0),
        store.connect(tmp_path, {}) as (db, ident),
    ):
        job = store.claim(
            db, source, parse([f"{CENTRE}:8000:{name}"]), 0, False, False, tmp_path, True, False
        )
        assert job
        original = decode.scan(job, None)
        assert not original[1]
        assert acquisitions == [(0, 61), (59, 121), (119, 172)]
        store.finish(db, ident, job, *original)
        query = "select sample_offset,seconds,mp3 from calls order by sample_offset"
        expected = db.execute(query).fetchall()
        assert [(offset / rate, seconds) for offset, seconds, _ in expected] == starts
        args = Namespace(reader=name, read_from="original", slices=None)
        for second in [59, 60, 159]:
            cut = json.loads(
                db.execute(
                    "select cut from intervals where sample_offset<=? order by sample_offset desc limit 1",
                    (second * rate,),
                ).fetchone()[0]
            )
            assert backfill.locate(args, tmp_path, backfill.Plan(), str(source), job.meta, cut)
            target = replace(job, saved=(cut,))
            replay = backfill.history(target, db, args, backfill.Plan())
            assert replay
            result = decode.scan(replay, None)
            assert not result[1]
            found = [
                (item["sample_offset"] / rate, item["seconds"])
                for row in result[0].values()
                for kind, item in row.output
                if kind == "calls"
            ]
            assert found == [
                (start, duration)
                for start, duration in starts
                if cut["start"] <= start < cut["stop"]
            ]
            store.finish(db, ident, target, *result)
            assert db.execute(query).fetchall() == expected
        # A partial retry cannot erase a previously complete clip.
        for row in original[0].values():
            for kind, item in row.output:
                if kind == "calls":
                    item["seconds"] = 1
        store.finish(db, ident, job, *original)
        assert db.execute(query).fetchall() == expected


def test_voice_flush_failure_is_local(tmp_path: Path) -> None:
    from unittest.mock import patch

    import numpy as np

    from airsweeper.harvest import decode, parse, store
    from airsweeper.harvest.calls import Calls
    from airsweeper.synth.scene import write_scene

    write_scene(tmp_path, "end", np.zeros(12000, "complex64"), CENTRE, 12000)
    with (
        patch.object(Calls, "finish", side_effect=ValueError("encoder")),
        patch.object(decode.events, "voice", return_value=[]),
        store.connect(tmp_path, {}) as (db, ident),
    ):
        plan = parse([f"{CENTRE}:8000:{name}" for name in ("listen-nfm", "observe")])
        job = store.claim(
            db, tmp_path / "end.sigmf-meta", plan, 0, False, False, tmp_path, True, False
        )
        assert job
        output = decode.scan(job, None)
        assert {req.decoder: error for req, error in output[1].items()} == {
            "listen-nfm": "ValueError"
        }
        assert {req.decoder for req, _ in output[0]} == {"observe"}
        store.finish(db, ident, job, *output)


def test_spilled_windows_release_descriptors_while_samples_are_live(tmp_path, monkeypatch):
    import resource

    import numpy as np

    from airsweeper.harvest import amateur
    from airsweeper.harvest.stream import Tuning, windows
    from airsweeper.sigmf import read_meta
    from airsweeper.synth.scene import write_scene

    write_scene(tmp_path, "spill", np.ones(12000, "complex64"), CENTRE, 12000)
    path = tmp_path / "spill.sigmf-meta"
    tune = Tuning(CENTRE, 8000)
    frames = list(windows(path, read_meta(path, sequential=True), {tune}))
    monkeypatch.setattr(amateur, "RESIDENT_LIMIT", 0)
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(128, soft), hard))
        held = list(amateur.extended(frames * 150, {tune: 1}, scratch=tmp_path))
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    assert len(held) == 150
    for frame, _ in held:
        np.testing.assert_array_equal(frame[2].iq, frames[0][2].iq)
