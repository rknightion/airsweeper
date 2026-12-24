import json
from contextlib import closing
from pathlib import Path

import numpy as np

from airsweeper import listen_store
from airsweeper.catalogue import Analysis, Catalogue, Observed
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.naming import Named
from airsweeper.sigmf import Meta, read_meta, write_iq
from airsweeper.synth.analogue import RATE, nfm
from airsweeper.web.collection import main


def test_collect(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    start = "2025-01-01T00:00:00Z"
    hz = 150000000
    folder = tmp_path / "recordings"
    recording = write_iq(
        folder,
        Meta("test", "ci16_le", RATE, hz, 0, start, ""),
        nfm(np.random.default_rng(2), 2) * 0.3,
    )
    path = folder / "test.sigmf-meta"
    survey = tmp_path / "catalogue.db"
    with closing(Catalogue(survey)) as cat:
        rec = cat.add_recording(recording, 100)
        candidate = Candidate(1, hz - 4500, hz + 4500, hz, 18, 22, 1, (Span(0.1, 1),))
        obs = Observed(candidate, Named("nfm-voice", Certainty.MEASURED), None, (), True)
        cat.store(rec, Analysis("test", 1, 1.0, -90.0, 0.0, 0, (), (obs,)))
    weak = tmp_path / "weak"
    weak.mkdir()
    finds = [
        {
            "type": kind,
            "f": 150 + i * 0.001,
            "count": 4,
            "clip": str(path),
            "certainty": "likely",
            "baud": 1200,
        }
        for i, kind in enumerate(("Test satellite", "AIS", "mobile-uplink", "wfm"))
    ]
    (weak / "scan.json").write_text(json.dumps({"start": start, "finds": finds}))
    store = tmp_path / "calls" / "listen.db"
    store.parent.mkdir(mode=0o700)
    (store.parent / "test.mp3").write_bytes(b"example")
    row = {"utc": start, "frequency_hz": hz, "seconds": 1, "file": "test.mp3", "sample_offset": 0}
    with listen_store.run(store, {}, program="harvest") as (db, run_id):
        listen_store.write(
            db,
            run_id,
            store.parent,
            [
                ("calls", {**row, "mode": "Test amateur", "encrypted": True}),
                ("calls", {**row, "mode": "Clear"}),
                (
                    "messages",
                    {
                        **row,
                        "format": "Packet",
                        "passed": True,
                        "check": "CRC",
                        "text": "omitted payload",
                    },
                ),
            ],
            {"path": str(path), "start": start, "hz": hz, "fs": RATE},
        )
    args = [
        "--config",
        str(config),
        "build",
        "--survey",
        str(survey),
        "--sensitive",
        str(weak),
        "--listen",
        str(store),
    ]
    main(args)
    main(args)
    site = tmp_path / "private/site"
    index = (site / "index.json").read_text()
    assert "omitted payload" not in index
    entries = {e["name"]: e for e in json.loads(index)["entries"]}
    assert len(entries) == 7
    assert entries["Test satellite"]["count"] == 4
    assert entries["Packet"]["certainty"] == "decoded"
    assert "audio" not in entries["Test amateur"]["examples"][0]
    assert (site / entries["Clear"]["examples"][0]["audio"]).read_bytes() == b"example"
    assert entries["Broadcast FM"]["examples"] == []
    assert entries["Mobile phone transmissions"]["examples"] == []
    sample = entries["Test satellite"]["examples"][0]
    assert (site / sample["eye"]).read_bytes().startswith(b"\x89PNG")
    assert read_meta(site / sample["iqmeta"]).centre_hz == hz
    survey_entry = next(e for e in entries.values() if e["methods"][0].startswith("Survey"))
    assert survey_entry["count"] == 1
    ex = survey_entry["examples"][0]
    assert (site / ex["audio"]).read_bytes().startswith(b"RIFF")
    assert (site / ex["long"]).read_bytes().startswith(b"\x89PNG")
    assert read_meta(site / ex["clipmeta"]).seconds == 0.05
    assert (site / ex["clip"]).stat().st_size < (site / ex["iq"]).stat().st_size
    entry = entries["Test satellite"]["slug"]
    main(["--config", str(config), "pin", entry, sample["id"]])
    main(["--config", str(config), "rename", entry, "New label"])
    (weak / "later.json").write_text(
        json.dumps({"start": "2025-01-02T00:00:00Z", "finds": [{**finds[0], "best_db": 20}]})
    )
    main(args)
    main(args)
    updated = next(
        e for e in json.loads((site / "index.json").read_text())["entries"] if e["slug"] == entry
    )
    assert updated["name"] == "New label" and updated["count"] == 8
    assert updated["first"].startswith("2025-01-01") and updated["last"].startswith("2025-01-02")
    assert updated["examples"][0]["pinned"] and len(updated["examples"]) == 2


def test_survey_excludes_parts_of_another_signal(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    survey = tmp_path / "catalogue.db"
    hz = 150_000_000
    with closing(Catalogue(survey)) as cat:
        rec = cat.add_recording(
            Meta("test", "ci16_le", RATE, hz, RATE, "2025-01-01T00:00:00Z", ""), 100
        )
        whole = Candidate(1, hz - 4500, hz + 4500, hz, 18, 22, 1, (Span(0.1, 1),))
        piece = Candidate(2, hz - 500, hz + 500, hz, 12, 15, 1, (Span(0.1, 1),))
        observations = (
            Observed(whole, Named("nfm-voice", Certainty.MEASURED), None, (), True),
            Observed(piece, Named(None, Certainty.UNKNOWN), None, (), True, inside=True),
        )
        cat.store(rec, Analysis("test", 1, 1.0, -90.0, 0.0, 0, (), observations))
    main(["--config", str(config), "build", "--survey", str(survey)])
    entries = json.loads((tmp_path / "private/site/index.json").read_text())["entries"]
    assert [(e["certainty"], e["count"]) for e in entries] == [("measured", 1)]


def test_reidentify_one_sighting_and_keep_group_edits(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    weak = tmp_path / "weak"
    weak.mkdir()
    start = "2025-01-01T00:00:00Z"
    write_iq(
        weak,
        Meta("test", "ci16_le", RATE, 150_000_000, 0, start, ""),
        nfm(np.random.default_rng(7), 2) * 0.3,
    )
    cmd = ["--config", str(config)]
    site = tmp_path / "private/site"
    first = {"f": 150, "clip": "test.sigmf-data", "count": 3}
    other = {"f": 150.001, "count": 2}
    known = {"type": "Test signal", "certainty": "measured"}

    def build(*finds):
        (weak / "scan.json").write_text(json.dumps({"start": start, "finds": finds}))
        main([*cmd, "build", "--sensitive", str(weak)])
        return {e["name"]: e for e in json.loads((site / "index.json").read_text())["entries"]}

    (old,) = build(first, other).values()
    slug = old["slug"]
    sample = old["examples"][0]["id"]
    main([*cmd, "pin", slug, sample])
    main([*cmd, "rename", slug, "My group"])
    main([*cmd, "note", slug, "Compare later"])
    entries = build({**first, **known}, other)
    assert set(entries) == {"My group", "Test signal"}
    group = entries["My group"]
    assert (group["count"], group["certainty"], group["note"], group["examples"]) == (
        2,
        "unidentified",
        "Compare later",
        [],
    )
    moved = entries["Test signal"]
    assert moved["count"] == 3 and moved["certainty"] == "measured"
    (ex,) = moved["examples"]
    assert ex["id"] == sample and ex["pinned"]
    entries = build(first, {**other, **known})
    assert entries["Test signal"]["count"] == 5
    old_page = (site / "e" / f"{slug}.html").read_text()
    assert "My group" in old_page and "Compare later" in old_page
    assert moved["slug"] + ".html" in old_page
    assert slug + ".html" in (site / "e" / (moved["slug"] + ".html")).read_text()


def test_identified_event_leaves_link_without_redirecting_future_unknowns(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    weak = tmp_path / "weak"
    weak.mkdir()
    site = tmp_path / "private/site"

    def build(*finds):
        (weak / "scan.json").write_text(
            json.dumps({"start": "2025-01-01T00:00:00Z", "finds": finds})
        )
        main(["--config", str(config), "build", "--sensitive", str(weak)])
        return json.loads((site / "index.json").read_text())["entries"]

    (old,) = build({"f": 150})
    known = {"f": 150, "type": "Test signal", "certainty": "measured"}
    (new,) = build(known)
    assert new["name"] == "Test signal" and new["slug"] != old["slug"]
    assert new["slug"] + ".html" in (site / "e" / (old["slug"] + ".html")).read_text()
    assert {e["slug"]: e["count"] for e in build(known, {"f": 151})} == {
        old["slug"]: 1,
        new["slug"]: 1,
    }


def test_late_recording_only_replaces_an_unpinned_preview(tmp_path: Path):
    import hashlib
    import sqlite3

    from airsweeper.web.collection import DB

    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    store = tmp_path / "calls" / "listen.db"
    store.parent.mkdir(mode=0o700)
    start = "2025-01-01T00:00:00Z"
    hz = 150_000_000
    meta = Meta("test", "ci16_le", RATE, hz, 0, start, "")
    write_iq(tmp_path, meta, nfm(np.random.default_rng(3), 2) * 0.3)
    with listen_store.run(store, {}, program="harvest") as (db, run_id):
        listen_store.write(
            db,
            run_id,
            store.parent,
            [
                (
                    "calls",
                    {
                        "mode": "nfm",
                        "utc": start,
                        "frequency_hz": hz + i * 1000,
                        "seconds": 1,
                        "file": f"{i}.mp3",
                        "sample_offset": 0,
                    },
                )
                for i in range(3)
            ],
            {"path": str(tmp_path / "test.sigmf-meta"), "start": start, "hz": hz, "fs": RATE},
        )
    cmd = ["--config", str(config)]
    build = [*cmd, "build", "--listen", str(store)]
    site = tmp_path / "private/site"

    def samples():
        (entry,) = json.loads((site / "index.json").read_text())["entries"]
        assert entry["count"] == 3
        return entry["slug"], sorted(entry["examples"], key=lambda ex: ex["f"])

    main(build)
    slug, (auto, pinned, manual) = samples()
    preview = site / auto["audio"]
    assert preview.read_bytes().startswith(b"RIFF")
    pinned_bytes = (site / pinned["audio"]).read_bytes()
    main([*cmd, "pin", slug, pinned["id"]])
    custom = b"personal clip"
    with closing(sqlite3.connect(tmp_path / "private" / DB)) as db, db:
        db.execute(
            "UPDATE media SET data=?,digest=? WHERE example=? AND role='audio'",
            (custom, hashlib.sha256(custom).hexdigest(), manual["id"]),
        )
    for i in range(3):
        (tmp_path / f"{i}.mp3").write_bytes(b"recording")
    main([*build, "--audio", str(tmp_path)])
    main(build)
    _, (updated, kept, personal) = samples()
    assert updated["audio"].endswith(".mp3")
    assert (site / updated["audio"]).read_bytes() == b"recording" and not preview.exists()
    assert "demod" not in updated and "demod" in auto
    assert (site / kept["audio"]).read_bytes() == pinned_bytes and kept["pinned"]
    assert (site / personal["audio"]).read_bytes() == custom
    assert auto["preview"] and not updated.get("preview") and not personal.get("preview")


def test_late_iq_adds_plots_without_overwriting_recording(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    store = tmp_path / "calls" / "listen.db"
    store.parent.mkdir(mode=0o700)
    start = "2025-01-01T00:00:00Z"
    hz = 150_000_000
    (store.parent / "call.mp3").write_bytes(b"first recording")
    with listen_store.run(store, {}, program="harvest") as (db, run_id):
        listen_store.write(
            db,
            run_id,
            store.parent,
            [
                (
                    "calls",
                    {
                        "mode": "nfm",
                        "utc": start,
                        "frequency_hz": hz,
                        "seconds": 1,
                        "file": "call.mp3",
                    },
                )
            ],
            {"path": str(tmp_path / "test.sigmf-meta"), "start": start, "hz": hz, "fs": RATE},
        )
    args = ["--config", str(config), "build", "--listen", str(store)]
    site = tmp_path / "private/site"
    main(args)
    write_iq(
        tmp_path,
        Meta("test", "ci16_le", RATE, hz, 0, start, ""),
        nfm(np.random.default_rng(4), 2) * 0.3,
    )
    (store.parent / "call.mp3").write_bytes(b"changed")
    main(args)
    (entry,) = json.loads((site / "index.json").read_text())["entries"]
    (sample,) = entry["examples"]
    assert "iq" in sample and (site / sample["long"]).read_bytes().startswith(b"\x89PNG")
    assert (site / sample["audio"]).read_bytes() == b"first recording"
    assert "demod" not in sample


def test_reimport_improves_existing_example_rank(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    weak = tmp_path / "weak"
    weak.mkdir()
    start = "2025-01-01T00:00:00Z"
    write_iq(
        weak,
        Meta("test", "ci16_le", RATE, 150_000_000, 0, start, ""),
        nfm(np.random.default_rng(4), 2) * 0.3,
    )
    for scores in ([1, 2, 3], [10, 2, 3, 4]):
        finds = [
            {
                "type": "Test",
                "f": 150 + i * 0.001,
                "clip": "test.sigmf-data",
                "best_db": score,
                "period_s": score,
            }
            for i, score in enumerate(scores)
        ]
        (weak / "scan.json").write_text(json.dumps({"start": start, "finds": finds}))
        main(["--config", str(config), "build", "--sensitive", str(weak)])
    (entry,) = json.loads((tmp_path / "private/site/index.json").read_text())["entries"]
    assert [ex["f"] for ex in entry["examples"]] == [150, 150.003, 150.002]
    assert entry["measurements"]["repeat_s"] == 10
