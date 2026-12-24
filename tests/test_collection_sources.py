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
