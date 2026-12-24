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
    entries: list[dict] = [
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
    (old / "test.mp3").write_bytes(b"original")
    (old / "test.sigmf-data").write_bytes(b"changed")
    entries[0]["examples"][0]["audio"] = "test.mp3"
    entries[0].update(first="2026", last="2027", count=4)
    (old / "index.json").write_text(json.dumps({"entries": entries}))
    main([*cmd, "legacy", str(old)])
    updated = next(
        e for e in json.loads((site / "index.json").read_text())["entries"] if e["slug"] == "old"
    )
    (richer,) = updated["examples"]
    assert "audio" in richer and (site / richer["audio"]).read_bytes() == b"original"
    assert (site / richer["iq"]).read_bytes() == b"fixture"
    assert (updated["first"], updated["last"], updated["count"]) == ("2025", "2027", 5)
    entries[0]["examples"][0]["encrypted"] = True
    (old / "index.json").write_text(json.dumps({"entries": entries}))
    main([*cmd, "legacy", str(old)])
    assert not (site / richer["audio"]).exists()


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


@pytest.mark.parametrize("new_name", ["DAB", "AIS", "Better identification"])
def test_reclassified_legacy_snapshot(tmp_path: Path, new_name: str):
    import json

    from airsweeper.web.collection import main

    config = tmp_path / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    old = tmp_path / "old"
    old.mkdir()
    for suffix in ("data", "meta"):
        (old / ("test.sigmf-" + suffix)).write_bytes(b"fixture")
    entry = {
        "slug": "item",
        "name": "Original",
        "category": "signal",
        "bands": ["VHF"],
        "methods": [],
        "measurements": {},
        "where": "VHF",
        "frequencies": [],
        "alternatives": [],
        "first": "2025",
        "last": "2025",
        "count": 1,
        "certainty": "likely",
        "strength": 12,
        "examples": [{"iq": "test.sigmf-data"}],
    }

    def build():
        (old / "index.json").write_text(json.dumps({"entries": [entry]}))
        main(["--config", str(config), "legacy", str(old)])
        return json.loads((tmp_path / "private/site/index.json").read_text())["entries"]

    (original,) = build()
    iq = tmp_path / "private/site" / original["examples"][0]["iq"]
    entry.update(name=new_name, certainty="measured", examples=[])
    updated = build()
    if new_name == "AIS":
        assert updated == [] and not iq.exists()
    else:
        (current,) = updated
        assert current["name"] == new_name
        assert iq.exists() == (new_name != "DAB")
        if new_name == "DAB":
            entry.update(name="Original", certainty="likely", examples=[{"iq": "test.sigmf-data"}])
            (replayed,) = build()
            assert replayed["name"] == "DAB" and not replayed["examples"]
