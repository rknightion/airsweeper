import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from airsweeper.web.collection import DB, connect, edit, example, transfer


def test_merge_and_backup(tmp_path: Path):
    root = tmp_path / "library"
    with closing(connect(root)) as db, db:
        for slug in ("a", "b", "c"):
            db.execute("INSERT INTO entries(slug,name) VALUES(?,?)", (slug, slug))
        example(db, "a", "one", 1, {}, {"audio": (".wav", b"test")})
        edit(db, "pin", "a", "one")
        edit(db, "rename", "a", "Name")
        edit(db, "note", "a", "Keep")
        edit(db, "merge", "a", "b")
        edit(db, "merge", "b", "c")
        for score in range(2, 7):
            example(db, "c", str(score), score, {}, {})
    backup = tmp_path / "backup"
    transfer(root, backup, restore=False)
    dest = tmp_path / "restore"
    transfer(backup, dest, restore=True)
    with closing(sqlite3.connect(dest / DB)) as restored:
        assert restored.execute("SELECT corrected,note FROM entries WHERE slug='c'").fetchone() == (
            "Name",
            "Keep",
        )
        assert restored.execute("SELECT target FROM entries WHERE slug='a'").fetchone() == ("c",)
        assert restored.execute("SELECT quality FROM examples ORDER BY quality").fetchall() == [
            (1,),
            (4,),
            (5,),
            (6,),
        ]
        assert restored.execute("SELECT data FROM media").fetchone() == (b"test",)
    (backup / DB).write_bytes(b"broken")
    with pytest.raises(ValueError, match="checksum"):
        transfer(backup, tmp_path / "bad", restore=True)


def test_static_import_and_edit(tmp_path: Path):
    import json

    from airsweeper.web.collection import main

    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    cmd = ["--config", str(config)]
    old = tmp_path / "old"
    old.mkdir()
    for suffix in ("data", "meta"):
        (old / ("test.sigmf-" + suffix)).write_bytes(b"fixture")
    common = {
        "category": "signal",
        "bands": ["VHF"],
        "methods": [["survey", "width", "", 1]],
        "measurements": {"Width": "8 kHz"},
        "where": "VHF",
        "frequencies": [[150, 1]],
        "alternatives": [],
        "first": "2025",
        "last": "2026",
        "count": 5,
        "certainty": "measured",
        "strength": 12,
        "examples": [{"iq": "test.sigmf-data"}],
    }
    entries = [
        {**common, "name": name, "slug": key}
        for key, name in (("old", "Test"), ("skip", "VDL Mode 2"), ("no", "DAB"))
    ]
    (old / "index.json").write_text(json.dumps({"entries": entries}))
    main([*cmd, "legacy", str(old)])
    main([*cmd, "note", "old", "<test>"])
    main([*cmd, "rename", "old", "Corrected"])
    main([*cmd, "legacy", str(old)])
    site = tmp_path / "private/site"
    assert {p.stem for p in (site / "e").glob("*.html")} == {"old", "skip", "no"}
    page = (site / "e/old.html").read_text()
    assert "&lt;test&gt;" in page and "Corrected" in page
    items = {e["slug"]: e for e in json.loads((site / "index.json").read_text())["entries"]}
    assert "skip" not in items and items["no"]["examples"] == []
    assert items["old"]["count"] == 5
    (sample,) = items["old"]["examples"]
    assert sample["pinned"] and (site / sample["iqmeta"]).read_bytes() == b"fixture"


@pytest.mark.parametrize("name", ["ACARS", "VDL2", "VDL Mode 2", "ADS-B", "adsb", "Mode S", "AIS"])
def test_exclusions(name: str):
    from airsweeper.web.collection import policy

    assert policy(name) == "omit"


@pytest.mark.parametrize(
    "name", ["FM broadcast", "Broadcast FM", "DAB+", "GSM", "5G", "LTE", "mobile-network", "NR"]
)
def test_metadata(name: str):
    from airsweeper.web.collection import policy

    assert policy(name) == "metadata"
