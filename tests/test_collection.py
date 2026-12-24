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


@pytest.mark.parametrize("edited", [False, True])
def test_legacy_import_order(tmp_path: Path, edited: bool):
    """Every permutation has the same winner, including across database reopens."""
    import itertools
    import json

    from airsweeper.web.collection import main

    weak = ("Original", "likely")
    suspect = ("AIS", "likely")
    blocked = ("AIS", "measured")
    clear = ("Confirmed", "measured")
    strong = ("Confirmed", "decoded")
    forbidden = ("ACARS", "decoded")
    metadata = ("DAB", "measured")
    # Three snapshots, expected identification, expected publication policy.
    cases = [
        ((weak, blocked, weak), blocked, "omit"),
        ((suspect, clear, strong), strong, "keep"),
        ((suspect, clear, forbidden), forbidden, "omit"),
        ((suspect, blocked, strong), strong, "keep"),
        ((suspect, blocked, forbidden), forbidden, "omit"),
        ((suspect, weak, suspect), weak, "keep"),
        ((suspect, weak, blocked), blocked, "omit"),
        ((weak, blocked, strong), strong, "keep"),
        ((weak, blocked, clear), clear, "keep"),
        ((weak, clear, forbidden), forbidden, "omit"),
        ((weak, blocked, forbidden), forbidden, "omit"),
        ((blocked, clear, forbidden), forbidden, "omit"),
        ((blocked, clear, strong), strong, "keep"),
        ((blocked, strong, forbidden), strong, "keep"),
        ((weak, metadata, blocked), metadata, "metadata"),
        ((metadata, clear, blocked), clear, "keep"),
        ((metadata, strong, weak), strong, "keep"),
        ((weak, metadata, weak), metadata, "metadata"),
        ((weak, clear, strong), strong, "keep"),
        ((weak, clear, ("Another", "measured")), clear, "keep"),
        ((blocked, ("ACARS", "measured"), weak), blocked, "omit"),
    ]
    old = tmp_path / "old"
    old.mkdir()
    for suffix in ("data", "meta"):
        (old / ("test.sigmf-" + suffix)).write_bytes(b"fixture")

    def snapshot(i, identity):
        name, certainty = identity
        return {
            "slug": f"item-{i}",
            "name": name,
            "certainty": certainty,
            "category": "signal",
            "bands": ["VHF"],
            "methods": [["survey", name, "", 1]],
            "measurements": {"Identification": name},
            "where": "VHF",
            "frequencies": [[150, 1]],
            "alternatives": [],
            "first": "2025",
            "last": "2026",
            "count": 5,
            "strength": 12,
            "examples": [{"iq": "test.sigmf-data"}],
        }

    config = tmp_path / "config.toml"
    for number, order in enumerate(itertools.permutations(range(3))):
        folder = tmp_path / str(number)
        config.write_text(f'[storage]\ncollection="{number}"')

        def load_snapshot(entries):
            (old / "index.json").write_text(json.dumps({"entries": entries}))
            main(["--config", str(config), "legacy", str(old)])

        if edited:
            load_snapshot([snapshot(i, ("Initial", "unidentified")) for i in range(len(cases))])
            with closing(connect(folder)) as db, db:
                for i in range(len(cases)):
                    edit(db, "rename", f"item-{i}", "My correction")
                    edit(db, "note", f"item-{i}", "Keep this")
        for j in order:
            load_snapshot([snapshot(i, inputs[j]) for i, (inputs, _, _) in enumerate(cases)])
        site = folder / "site"
        published = {e["slug"]: e for e in json.loads((site / "index.json").read_text())["entries"]}
        with closing(connect(folder)) as db:
            for i, (inputs, (name, certainty), rule) in enumerate(cases):
                slug = f"item-{i}"
                context = (inputs, order)
                assert (slug in published) == (rule != "omit"), context
                if edited:
                    assert tuple(
                        db.execute(
                            "SELECT corrected,note FROM entries WHERE slug=?", (slug,)
                        ).fetchone()
                    ) == ("My correction", "Keep this")
                if rule == "omit":
                    assert "excluded" in (site / "e" / (slug + ".html")).read_text()
                    continue
                entry = published[slug]
                assert entry["name"] == ("My correction" if edited else name), context
                assert entry["note"] == ("Keep this" if edited else "")
                assert entry["certainty"] == certainty and entry["count"] == 5, context
                assert entry["measurements"]["Identification"] == name, context
                assert len(entry["examples"]) == int(rule == "keep"), context
            omitted = {
                r["slug"]: (r["name"], r["certainty"]) for r in db.execute("SELECT * FROM omitted")
            }
            assert omitted == {
                f"item-{i}": (name, {"likely": 1, "measured": 2, "decoded": 3}[level])
                for i, (_, (name, level), rule) in enumerate(cases)
                if rule == "omit"
            }
            expected = sum(rule == "keep" for _, _, rule in cases)
            assert db.execute("SELECT count(*) FROM examples").fetchone()[0] == expected
            assert len(list((site / "media").glob("*.sigmf-data"))) == expected


def test_upgrade_unknown_exclusion(tmp_path: Path):
    import json

    from airsweeper.web.gallery import migrate

    with closing(sqlite3.connect(tmp_path / DB)) as db, db:
        db.execute("CREATE TABLE omitted(slug TEXT PRIMARY KEY)")
        db.execute("INSERT INTO omitted VALUES('item')")
    with closing(connect(tmp_path)) as db, db:
        entry = {
            "slug": "item",
            "name": "Original",
            "certainty": "likely",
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
            "strength": 12,
            "examples": [],
        }
        for name, level, visible in (
            ("Original", "likely", False),
            ("AIS", "measured", False),
            ("Original", "measured", True),
        ):
            entry.update(name=name, certainty=level)
            (tmp_path / "index.json").write_text(json.dumps({"entries": [entry]}))
            migrate(db, tmp_path)
            assert db.execute("SELECT count(*) FROM sightings").fetchone()[0] == int(visible)
