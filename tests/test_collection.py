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
    (old / "test.sigmf-data").write_bytes(b"fixture")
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
    site = tmp_path / "private/site"
    first = json.loads((site / "index.json").read_text())["entries"]
    assert not next(e for e in first if e["slug"] == "old")["examples"]
    (old / "test.sigmf-meta").write_bytes(b"fixture")
    main([*cmd, "note", "old", "<test>"])
    main([*cmd, "rename", "old", "Corrected"])
    main([*cmd, "legacy", str(old)])
    assert {p.stem for p in (site / "e").glob("*.html")} == {"old", "skip", "no"}
    page = (site / "e/old.html").read_text()
    assert "&lt;test&gt;" in page and "Corrected" in page
    items = {e["slug"]: e for e in json.loads((site / "index.json").read_text())["entries"]}
    assert "skip" not in items and items["no"]["examples"] == []
    assert items["old"]["count"] == 5
    (sample,) = items["old"]["examples"]
    assert sample["pinned"] and (site / sample["iqmeta"]).read_bytes() == b"fixture"

    (old / "test.sigmf-data").write_bytes(b"changed")
    entries[0]["examples"][0]["audio"] = "test.mp3"
    entries[0].update(first="2026", last="2027", count=4)
    (old / "index.json").write_text(json.dumps({"entries": entries}))
    main([*cmd, "legacy", str(old)])
    (old / "test.mp3").write_bytes(b"original")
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


def _gallery_inputs(root: Path) -> Path:
    import numpy as np

    from airsweeper.sigmf import Meta, write_iq
    from airsweeper.synth.pulses import fsk
    from airsweeper.web.finds import Find, add

    config = root / "config.toml"
    config.write_text('[storage]\ncollection="private"')
    start = "2025-01-01T01:02:03.123456+00:00"
    hz = 123_456_789
    iq, rate = fsk(np.random.default_rng(7), 12)
    write_iq(root, Meta("synthetic", "ci16_le", rate, hz, 0, start, ""), iq * 0.3)
    with closing(connect(root / "private")) as db, db:
        add(
            db,
            Find(
                "generated-example",
                "unknown",
                hz,
                start,
                1200,
                0,
                12,
                "Survey",
                "Shape",
                {"snr_db": 12.3456789, "burst_s": 0.0123456789, "other_metric": 0.123456789},
                root / "synthetic.sigmf-meta",
            ),
        )
        slug = db.execute("SELECT slug FROM sightings").fetchone()[0]
        sound = db.execute("SELECT data FROM media WHERE role='audio'").fetchone()[0]
        example(db, slug, "kept-example", 10, {}, {"audio": (".wav", sound)}, pinned=True)
        add(db, Find("other", "Test signal", hz, start, 1200, 2, 12, "Survey", "Shape", {}, None))
    return config


def test_published_gallery_presentation(tmp_path: Path):
    import json
    import re

    from airsweeper.web.collection import main

    config = _gallery_inputs(tmp_path)
    library = tmp_path / "private"
    stored = (library / DB).read_bytes()
    main(["--config", str(config), "build"])
    site = library / "site"
    index = (site / "index.html").read_text()
    entries = json.loads((site / "index.json").read_text())["entries"]
    entry = next(e for e in entries if e["certainty"] == "unidentified")
    slug = entry["slug"]
    page = (site / "e" / f"{slug}.html").read_text()

    assert '<option value="unidentified">unknown</option>' in index, (
        "gallery should show unknown while keeping the stored filter value"
    )
    assert f'href="e/{slug}.html" data-level="unidentified"' in index
    assert "<code>" + slug + "</code>" in page
    assert "2025-01-01 01:02:03 UTC" in page and ".123456+00:00" not in page
    assert "Survey · unknown · Shape" in page
    assert "<dt>Signal strength</dt><dd>12.346 dB</dd>" in page
    assert "<dt>Burst length</dt><dd>12.346 ms</dd>" in page
    assert "<dt>other metric</dt><dd>0.123</dd>" in page
    assert "12.3456789" not in page

    audio = re.findall(r"<audio\b[^>]*>", page)
    assert len(audio) == 2
    for key in ("generated-example", "kept-example"):
        assert f"<code>{key}</code>" in page
        (tag,) = (tag for tag in audio if key in tag)
        name = re.search(r'\baria-label="([^"]+)"', tag)
        assert name and key in name[1]
        assert ("generated" in name[1].lower().replace(key, "")) == (key == "generated-example")

    assert entry["first"] == "2025-01-01T01:02:03.123456+00:00"
    assert entry["methods"] == ["Survey · unidentified · Shape"]
    assert entry["measurements"]["burst_s"] == 0.0123456789
    generated = next(ex for ex in entry["examples"] if ex["id"] == "generated-example")
    assert generated["snr"] == 12.3456789 and generated["preview"] is True
    assert (library / DB).read_bytes() == stored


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


def import_cases():
    weak = ("Original", "likely")
    suspect = ("AIS", "likely")
    blocked = ("AIS", "measured")
    clear = ("Confirmed", "measured")
    strong = ("Confirmed", "decoded")
    forbidden = ("ACARS", "decoded")
    metadata = ("DAB", "measured")
    # Three snapshots, expected identification, expected publication policy.
    return [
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


@pytest.mark.parametrize("edited", [False, True])
def test_legacy_import_order(tmp_path: Path, edited: bool):
    """Every permutation has the same winner, including across database reopens."""
    import itertools
    import json

    from airsweeper.web.collection import main

    cases = import_cases()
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

        retained = set()

        def load_snapshot(entries, folder=folder, retained=retained):
            (old / "index.json").write_text(json.dumps({"entries": entries}))
            main(["--config", str(config), "legacy", str(old)])
            for entry in json.loads((folder / "site/index.json").read_text())["entries"]:
                retained.update(item["id"] for item in entry["examples"])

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
            # Legacy examples start pinned. A reclassification withdraws
            # them from publication without deleting the private originals.
            assert {r[0] for r in db.execute("SELECT id FROM examples")} == retained
            assert {r[0] for r in db.execute("SELECT id FROM examples WHERE pinned=1")} == retained
            assert {
                r[0] for r in db.execute("SELECT example FROM media WHERE role='iq'")
            } == retained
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


@pytest.mark.parametrize("edited", [False, True])
def test_native_import_order(tmp_path: Path, edited: bool):
    import itertools
    import json

    from airsweeper.web.finds import Find, add
    from airsweeper.web.gallery import publish

    audio = tmp_path / "fixture.mp3"
    audio.write_bytes(b"fixture")
    levels = {"unidentified": 0, "likely": 1, "measured": 2, "decoded": 3}

    def event(identity):
        name, level = identity
        return Find(
            "event",
            name,
            150_000_000,
            "2025-01-01",
            1000,
            levels[level],
            12,
            "Test",
            name,
            {"Identification": name},
            None,
            count=5,
            audio=audio,
            call=True,
        )

    for i, (inputs, (name, certainty), rule) in enumerate(import_cases()):
        for j, order in enumerate(itertools.permutations(range(3))):
            folder = tmp_path / f"{i}-{j}"
            site = folder / "site"
            context = (inputs, order)
            with closing(connect(folder)) as db, db:
                if edited:
                    # Seed the user's group at the lowest possible certainty.
                    add(db, event((name if rule == "keep" else "Original", "unidentified")))
                    slug = db.execute("SELECT slug FROM sightings").fetchone()[0]
                    edit(db, "rename", slug, "My correction")
                    edit(db, "note", slug, "Keep this")
                    edit(db, "pin", slug, "event")
                for pos in order:
                    add(db, event(inputs[pos]))
                publish(db, site)
                if edited:
                    assert tuple(
                        db.execute(
                            "SELECT corrected,note FROM entries WHERE slug=?", (slug,)
                        ).fetchone()
                    ) == ("My correction", "Keep this")
                    assert [
                        tuple(r)
                        for r in db.execute(
                            "SELECT data,pinned FROM media JOIN examples ON example=id WHERE example='event'"
                        )
                    ] == [(b"fixture", 1)], context
                entries = json.loads((site / "index.json").read_text())["entries"]
                assert len(entries) == int(rule != "omit"), context
                assert len(list((site / "media").glob("*.mp3"))) == int(rule == "keep"), context
                if rule == "omit":
                    assert not db.execute("SELECT 1 FROM sightings").fetchone()
                if not edited and rule != "keep":
                    assert not db.execute("SELECT 1 FROM media").fetchone()
                if entries:
                    (entry,) = entries
                    assert entry["certainty"] == certainty and entry["count"] == 5, context
                    assert entry["measurements"]["Identification"] == name, context
                    if rule == "keep":
                        assert entry["name"] == ("My correction" if edited else name), context
                        assert entry["note"] == ("Keep this" if edited else "")
                    assert len(entry["examples"]) == int(rule == "keep"), context


def test_import_deletions_stay_in_the_collection_policy():
    import ast
    import re

    from airsweeper.web import collection

    deletes = re.compile(r'\bDELETE\s+FROM\s+["\x60\[]?(sightings|examples|media)\b', re.IGNORECASE)
    for path in Path(collection.__file__).parent.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in tree.body:
            if (
                path.name == "collection.py"
                and isinstance(node, ast.FunctionDef)
                and node.name in {"apply_import", "edit"}
            ):
                continue
            for part in ast.walk(node):
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    assert not deletes.search(part.value), (path.name, part.lineno)


def test_weaker_replay_cannot_remove_a_pinned_call(tmp_path: Path):
    from dataclasses import replace

    from airsweeper.web.finds import Find, add

    audio = tmp_path / "fixture.mp3"
    audio.write_bytes(b"fixture")
    clear = Find(
        "event",
        "Confirmed",
        150_000_000,
        "2025-01-01",
        1000,
        3,
        12,
        "Test",
        "CRC",
        {},
        None,
        audio=audio,
        call=True,
    )
    with closing(connect(tmp_path)) as db, db:
        add(db, clear)
        slug = db.execute("SELECT slug FROM sightings").fetchone()[0]
        edit(db, "pin", slug, "event")
        for kind in ("AIS", "DAB", "Confirmed"):
            add(db, replace(clear, kind=kind, level=1, encrypted=True))
            assert [
                tuple(r)
                for r in db.execute(
                    "SELECT certainty,pinned,data FROM sightings s JOIN examples e ON s.id=e.id JOIN media m ON m.example=e.id"
                )
            ] == [(3, 1, b"fixture")]


def test_added_audio_survives_encryption_and_reclassification(tmp_path: Path):
    from dataclasses import replace

    from airsweeper.web.collection import add_media
    from airsweeper.web.finds import Find, add
    from airsweeper.web.gallery import publish

    site = tmp_path / "site"
    original = Find(
        "event", "Test", 150_000_000, "2025-01-01", 1000, 1, 12, "Test", "Shape", {}, None
    )
    with closing(connect(tmp_path)) as db, db:
        add(db, original)
        slug = db.execute("SELECT slug FROM sightings").fetchone()[0]
        example(db, slug, "event", 1, {}, {})
        add_media(db, "event", {"audio": (".mp3", b"added")})
        for n in range(4):
            example(db, slug, str(n), n + 2, {}, {"iq": (".sigmf-data", b"test")}, automatic=True)
        publish(db, site)
        audio = site / "media/event-audio.mp3"
        assert audio.read_bytes() == b"added"
        for kind, level, encrypted in (("Test", 1, True), ("DAB", 2, False), ("AIS", 3, False)):
            add(db, replace(original, kind=kind, level=level, encrypted=encrypted))
            publish(db, site)
            assert not audio.exists()
            assert (
                db.execute("SELECT data FROM media WHERE example='event'").fetchone()[0] == b"added"
            )
        add(db, replace(original, level=3))
        publish(db, site)
        assert audio.read_bytes() == b"added"


def test_excluding_one_merged_event_keeps_the_other_visible(tmp_path: Path):
    import json
    from dataclasses import replace

    from airsweeper.web.finds import Find, add
    from airsweeper.web.gallery import publish

    audio = tmp_path / "fixture.mp3"
    audio.write_bytes(b"fixture")
    a = Find(
        "a",
        "First",
        150_000_000,
        "2025-01-01",
        1000,
        1,
        12,
        "Test",
        "Shape",
        {},
        None,
        audio=audio,
        call=True,
    )
    b = replace(a, key="b", kind="Second")
    with closing(connect(tmp_path)) as db, db:
        add(db, a)
        add(db, b)
        groups = dict(db.execute("SELECT id,slug FROM sightings"))
        edit(db, "pin", groups["a"], "a")
        edit(db, "merge", groups["a"], groups["b"])
        for event, expected in (
            (replace(a, kind="AIS", level=2), {"b"}),
            (a, {"b"}),
            (replace(a, level=3), {"a", "b"}),
        ):
            add(db, event)
            publish(db, tmp_path / "site")
            (entry,) = json.loads((tmp_path / "site/index.json").read_text())["entries"]
            assert {ex["id"] for ex in entry["examples"]} == expected
            assert entry["slug"] == groups["b"]
            assert entry["count"] == len(expected)
            assert db.execute("SELECT count(*) FROM media").fetchone()[0] == 2
