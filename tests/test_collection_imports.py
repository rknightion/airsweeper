"""Collection import coverage. Each letter names a test below or in test_collection.

Source                Encryption  Omit  Metadata  Certainty  User clips  Replay  Missing
Survey                R           R     R         R,N        R,U         R,N     R
Sensitive scan        R           R     R         R,N        R,U         R,N     R
Listen observations   R           R     R         R,N        R,U         R,N     R
Listen calls          R           R     R         R,N        R,U         R,N     R
Listen messages       R           R     R         R,N        R,U         R,N     R
Legacy                S           S     S         L          S           S,L     S

R test_reader_rules, S test_static_import_and_edit, N test_native_import_order,
L test_legacy_import_order, U test_added_audio_survives_encryption_and_reclassification.
The current listen writer rejects encrypted messages, so we also exercise the stored flag directly.
"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest

from airsweeper import listen_store
from airsweeper.catalogue import Analysis, Catalogue, Observed
from airsweeper.model import Candidate, Certainty, Evidence, Finding, Span
from airsweeper.naming import Named
from airsweeper.sigmf import Meta, write_iq
from airsweeper.synth.analogue import RATE, nfm
from airsweeper.web.collection import DB, main
from airsweeper.web.finds import survey

START = "2025-01-01T00:00:00Z"
HZ = 150_000_000
KINDS = (
    "dmr",
    "nfm-voice",
    "am-voice",
    "ais",
    "acars",
    "vdl2",
    "ads-b",
    "mode-s",
    "wfm",
    "dab",
    "lte",
)


def source(root: Path, reader: str) -> list[str]:
    recording = root / "recordings/test.sigmf-meta"
    flags_by_kind = {"dmr": True, "nfm-voice": False}
    rows = [(kind, HZ + i * 1000, flags_by_kind.get(kind)) for i, kind in enumerate(KINDS)]
    if reader == "survey":
        path = root / "survey.db"
        with closing(Catalogue(path)) as cat:
            rec = cat.add_recording(Meta("test", "ci16_le", RATE, HZ, RATE, START, ""), 100)
            observations = []
            for i, (kind, hz, flag) in enumerate(rows):
                candidate = Candidate(i + 1, hz - 4500, hz + 4500, hz, 18, 22, 1, (Span(0.1, 1),))
                # Conflicting detectors must neither duplicate the event nor mask encryption.
                flags = (True, False) if flag else (() if flag is None else (False,))
                findings = tuple(
                    Finding(
                        detector,
                        1,
                        Evidence(
                            kind, Certainty.MEASURED, 0.5, {"encrypted": bit, "unrelated": 99}
                        ),
                    )
                    for detector, bit in zip(("fourfsk", "other"), flags, strict=False)
                )
                observations.append(
                    Observed(candidate, Named(kind, Certainty.MEASURED), None, findings, True)
                )
            cat.store(rec, Analysis("test", 1, 1.0, -90.0, 0.0, 0, (), tuple(observations)))
        return ["--survey", str(path)]
    if reader == "sensitive":
        finds = [
            {
                "type": kind,
                "f": hz / 1e6,
                "certainty": "measured",
                "clip": str(recording),
                "encrypted": flag,
            }
            for kind, hz, flag in rows
        ]
        (root / "scan.json").write_text(json.dumps({"start": START, "finds": finds}))
        return ["--sensitive", str(root)]
    store = root / "listen.db"
    events = [
        (
            reader,
            {
                "utc": START,
                "frequency_hz": hz,
                "sample_offset": 0,
                "mode": kind,
                "seconds": 1,
                "file": "test.mp3",
                "encrypted": False if reader == "messages" else flag,
                "passed": True,
                "check": "CRC",
            },
        )
        for kind, hz, flag in rows
    ]
    with listen_store.run(store, {}, program="harvest") as (db, run_id):
        listen_store.write(
            db, run_id, root, events, {"path": str(recording), "start": START, "hz": HZ, "fs": RATE}
        )
        if reader == "messages":
            db.execute("UPDATE messages SET encrypted=1 WHERE frequency_hz=?", (HZ,))
    return ["--listen", str(store)]


@pytest.mark.parametrize("reader", ["survey", "sensitive", "observations", "calls", "messages"])
def test_reader_rules(tmp_path: Path, reader: str):
    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    cmd = ["--config", str(config)]
    args = [*cmd, "build", *source(tmp_path, reader)]
    site = tmp_path / "private/site"

    def build():
        main(args)
        return json.loads((site / "index.json").read_text())["entries"]

    entries = build()
    assert len(entries) == 6
    assert all(not e["examples"] for e in entries)
    write_iq(
        tmp_path / "recordings",
        Meta("test", "ci16_le", RATE, HZ, 0, START, ""),
        nfm(np.random.default_rng(2), 2) * 0.3,
    )
    (tmp_path / "test.mp3").write_bytes(b"fixture")
    entries = build()
    assert sum(not e["examples"] for e in entries) == 3
    assert all(
        e["certainty"] == ("decoded" if reader == "messages" else "measured") for e in entries
    )
    clips = {e["examples"][0]["f"]: e for e in entries if e["examples"]}
    assert set(clips) == {150, 150.001, 150.002}
    for freq, entry in clips.items():
        (sample,) = entry["examples"]
        assert ("audio" in sample) == (freq != 150)
        assert (site / sample["iq"]).is_file()
    clear = clips[150.001]
    main([*cmd, "pin", clear["slug"], clear["examples"][0]["id"]])
    replay = build()
    assert all(e["count"] == 1 for e in replay)
    assert next(e for e in replay if e["slug"] == clear["slug"])["examples"][0]["pinned"]
    if reader == "survey":
        finds = list(survey(tmp_path / "survey.db"))
        assert len(finds) == len(KINDS)
        assert {f.kind: f.facts.get("encrypted") for f in finds if f.hz <= HZ + 2000} == {
            "dmr": True,
            "nfm-voice": False,
            "am-voice": None,
        }
        assert all("unrelated" not in f.facts for f in finds)

        # A detector can report encryption after a preview has been pinned.
        key = clear["examples"][0]["id"]
        preview = site / clear["examples"][0]["audio"]
        original = preview.read_bytes()
        with closing(sqlite3.connect(tmp_path / "survey.db")) as db, db:
            db.execute(
                "UPDATE evidence SET facts=? WHERE type='nfm-voice'",
                (json.dumps({"encrypted": True}),),
            )
        changed = next(e for e in build() if e["slug"] == clear["slug"])
        assert "audio" not in changed["examples"][0]
        assert not preview.exists()
        with closing(sqlite3.connect(tmp_path / "private" / DB)) as db:
            assert db.execute(
                "SELECT data FROM media WHERE example=? AND role='audio'", (key,)
            ).fetchone() == (original,)
