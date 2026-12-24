"""Persistent personal collection. Only the static site can be thrown away."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from airsweeper.config import load

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries(
 slug TEXT PRIMARY KEY, name TEXT NOT NULL, corrected TEXT, note TEXT DEFAULT '',
 target TEXT, category TEXT, band TEXT);
CREATE TABLE IF NOT EXISTS sightings(
 id TEXT PRIMARY KEY, slug TEXT, first TEXT, last TEXT, count INTEGER, hz INTEGER,
 certainty INTEGER, quality REAL, source TEXT, method TEXT, measurements TEXT);
CREATE INDEX IF NOT EXISTS by_type ON sightings(slug,quality DESC);
CREATE TABLE IF NOT EXISTS examples(
 id TEXT PRIMARY KEY, slug TEXT, quality REAL, pinned INTEGER, details TEXT);
CREATE INDEX IF NOT EXISTS ranked ON examples(slug,pinned,quality DESC);
CREATE TABLE IF NOT EXISTS media(
 example TEXT REFERENCES examples(id) ON DELETE CASCADE, role TEXT, extension TEXT,
 digest TEXT, data BLOB, PRIMARY KEY(example,role));
CREATE TABLE IF NOT EXISTS event_identity(id TEXT PRIMARY KEY,name TEXT,certainty INTEGER,rule TEXT);
CREATE TABLE IF NOT EXISTS withheld(id TEXT PRIMARY KEY,hidden INTEGER,silent INTEGER);
CREATE TABLE IF NOT EXISTS generated(
 example TEXT,role TEXT,digest TEXT,PRIMARY KEY(example,role),
 FOREIGN KEY(example,role) REFERENCES media(example,role) ON DELETE CASCADE);
CREATE VIEW IF NOT EXISTS disposable AS
 SELECT e.id,e.slug,e.quality FROM examples e WHERE e.pinned=0 AND NOT EXISTS(
 SELECT 1 FROM media m LEFT JOIN generated g ON g.example=m.example AND g.role=m.role
 WHERE m.example=e.id AND g.digest IS NOT m.digest);
CREATE TABLE IF NOT EXISTS reidentified(slug TEXT PRIMARY KEY, destination TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS legacy_examples(id TEXT PRIMARY KEY, original TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS omitted(slug TEXT PRIMARY KEY, name TEXT, certainty INTEGER);
"""
LEVELS = ("unidentified", "likely", "measured", "decoded")
DB = "collection.sqlite"
LIMIT = 3


def identifier(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]


def safe_slug(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        raise ValueError("Invalid entry identifier")
    return value


def policy(name: str) -> str:
    words = re.sub(r"[^a-z0-9]+", " ", name.lower())
    if re.search(r"\b(acars|vdl *(mode *)?2|ads *b|mode *s|ais)\b", words):
        return "omit"
    if re.search(
        r"\b(wfm|rds|fm radio|fm broadcast|broadcast fm|dab|mobile (phone|network|uplink)|"
        r"cellular|gsm|gprs|lte|nr|umts|wcdma|cdma2000|frmcs|nb *iot|[2345]g)\b",
        words,
    ):
        return "metadata"
    return "keep"


def connect(folder: Path) -> sqlite3.Connection:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(folder / DB, timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    # Older collections kept only the link. Do not invent an identification.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if "certainty" not in {row["name"] for row in db.execute("PRAGMA table_info(omitted)")}:
            db.execute("ALTER TABLE omitted ADD COLUMN name TEXT")
            db.execute("ALTER TABLE omitted ADD COLUMN certainty INTEGER")
    return db


def resolve(db: sqlite3.Connection, slug: str) -> str:
    row = db.execute("SELECT target FROM entries WHERE slug=?", (slug,)).fetchone()
    if not row:
        raise ValueError(f"Unknown entry {slug}")
    return row[0] or slug


@dataclass(frozen=True)
class Identification:
    event: str
    name: str
    level: int
    rule: str
    original: str | None = None
    items: tuple[tuple[str, bool], ...] = ()


def apply_import(
    db: sqlite3.Connection, incoming: Identification | None = None, *, trim_slug: str | None = None
) -> Literal["keep", "replace", "strip media", "omit"]:
    """Compare original evidence before changing visibility or discarding anything.

    Display corrections and notes belong to the owner, never to the ranking.
    Only unpinned examples with exclusively automatic media may be evicted.
    """
    if trim_slug is not None:
        db.execute(
            """DELETE FROM examples WHERE id IN
            (SELECT id FROM disposable WHERE slug=? ORDER BY quality DESC,id LIMIT -1 OFFSET ?)""",
            (trim_slug, LIMIT),
        )
        return "keep"
    assert incoming is not None
    event, original = incoming.event, incoming.original
    name, level, rule = incoming.name, incoming.level, incoming.rule
    if original is not None:
        previous = db.execute(
            """SELECT certainty,name,'omit' AS rule FROM omitted WHERE slug=?
            UNION ALL SELECT s.certainty,e.name,NULL FROM sightings s JOIN entries e ON e.slug=? WHERE s.id=?""",
            (original, original, event),
        ).fetchone()
    else:
        # A merge can change the group's name. Compare the event's own
        # identification, falling back to the group for older collections.
        previous = db.execute(
            """SELECT certainty,name,rule FROM event_identity WHERE id=?
            UNION ALL SELECT s.certainty,e.name,NULL FROM sightings s JOIN entries e ON e.slug=s.slug WHERE s.id=?""",
            (event, event),
        ).fetchone()
    if previous:
        if previous["certainty"] is None:
            if rule != "omit" and level < LEVELS.index("decoded"):
                return "keep"
        else:
            priority = {"omit": 0, "metadata": 1, "keep": 2}
            prior = previous["rule"] or policy(previous["name"])
            if (level, priority[rule], name) < (
                previous["certainty"],
                priority[prior],
                previous["name"],
            ):
                return "keep"

    if original is not None:
        db.executemany(
            "INSERT OR IGNORE INTO legacy_examples VALUES(?,?)",
            ((key, original) for key, _ in incoming.items),
        )
        keys = [
            r[0] for r in db.execute("SELECT id FROM legacy_examples WHERE original=?", (original,))
        ]
        if rule == "omit":
            db.execute(
                "INSERT OR REPLACE INTO omitted(slug,name,certainty) VALUES(?,?,?)",
                (original, name, level),
            )
        else:
            db.execute("DELETE FROM omitted WHERE slug=?", (original,))
    else:
        db.execute(
            "INSERT OR REPLACE INTO event_identity VALUES(?,?,?,?)", (event, name, level, rule)
        )
        keys = [event]

    encrypted = dict(incoming.items)
    for key in keys:
        if rule != "keep":
            db.execute(
                "DELETE FROM examples WHERE id IN (SELECT id FROM disposable WHERE id=?)", (key,)
            )
            db.execute(
                "INSERT OR IGNORE INTO withheld SELECT id,1,0 FROM examples WHERE id=?", (key,)
            )
            db.execute("UPDATE withheld SET hidden=1 WHERE id=?", (key,))
        elif encrypted.get(key):
            db.execute(
                "DELETE FROM media WHERE role='audio' AND example IN (SELECT id FROM disposable WHERE id=?)",
                (key,),
            )
            db.execute("INSERT OR REPLACE INTO withheld VALUES(?,0,1)", (key,))
        elif key in encrypted:
            db.execute("DELETE FROM withheld WHERE id=?", (key,))
        else:
            db.execute("UPDATE withheld SET hidden=0 WHERE id=?", (key,))
    if rule == "omit":
        db.execute("DELETE FROM sightings WHERE id=?", (event,))
        return "omit"
    return "strip media" if rule == "metadata" else "replace"


def edit(db: sqlite3.Connection, action: str, slug: str, value: str) -> None:
    slug = resolve(db, slug)
    if action == "merge":
        dest = resolve(db, value)
        if slug == dest:
            raise ValueError("Already the same entry")
        old = db.execute("SELECT corrected,note FROM entries WHERE slug=?", (slug,)).fetchone()
        db.execute(
            """UPDATE entries SET corrected=coalesce(corrected,?),
            note=trim(note||char(10)||?,char(10)) WHERE slug=?""",
            (old[0], old[1], dest),
        )
        db.execute("UPDATE entries SET target=? WHERE slug=? OR target=?", (dest, slug, slug))
        db.execute("UPDATE sightings SET slug=? WHERE slug=?", (dest, slug))
        db.execute("UPDATE examples SET slug=? WHERE slug=?", (dest, slug))
        apply_import(db, trim_slug=dest)
    elif action in ("pin", "unpin"):
        if not db.execute(
            "UPDATE examples SET pinned=? WHERE slug=? AND id=?", (action == "pin", slug, value)
        ).rowcount:
            raise ValueError("Unknown example")
        apply_import(db, trim_slug=slug)
    elif action == "rename":
        db.execute("UPDATE entries SET corrected=? WHERE slug=?", (value, slug))
    elif action == "note":
        db.execute("UPDATE entries SET note=? WHERE slug=?", (value, slug))
    else:
        raise ValueError(action)


def example(
    db: sqlite3.Connection,
    slug: str,
    key: str,
    quality: float,
    details: dict[str, Any],
    media: dict[str, tuple[str, bytes]],
    *,
    pinned: bool = False,
    automatic: bool = False,
) -> None:
    db.execute(
        "INSERT INTO examples VALUES(?,?,?,?,?)", (key, slug, quality, pinned, json.dumps(details))
    )
    add_media(db, key, media, automatic=automatic)
    apply_import(db, trim_slug=slug)


def add_media(
    db: sqlite3.Connection,
    key: str,
    media: dict[str, tuple[str, bytes]],
    *,
    automatic: bool = False,
) -> None:
    """Fill missing roles without overwriting clips the owner already has."""
    for role, (ext, data) in media.items():
        digest = hashlib.sha256(data).hexdigest()
        inserted = db.execute(
            "INSERT INTO media VALUES(?,?,?,?,?) ON CONFLICT(example,role) DO NOTHING",
            (key, role, ext, digest, data),
        )
        if automatic and inserted.rowcount:
            db.execute("INSERT INTO generated VALUES(?,?,?)", (key, role, digest))


def checksum(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def transfer(source: Path, dest: Path, *, restore: bool) -> None:
    original = source / DB
    if restore and checksum(original) != (source / "SHA256").read_text().strip():
        raise ValueError("Collection checksum mismatch")
    with closing(sqlite3.connect(original.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("SELECT slug FROM entries LIMIT 1")
        dest.mkdir(mode=0o700, parents=True)
        with closing(sqlite3.connect(dest / DB)) as copy:
            db.backup(copy)
    if not restore:
        (dest / "SHA256").write_text(checksum(dest / DB) + "\n")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    commands = parser.add_subparsers(required=True, dest="action")
    for action in ("pin", "unpin", "rename", "note", "merge"):
        sub = commands.add_parser(action)
        sub.add_argument("entry")
        sub.add_argument("value")
    for action in ("export", "restore", "legacy"):
        commands.add_parser(action).add_argument("folder", type=Path)
    build = commands.add_parser("build")
    for key in ("survey", "sensitive", "listen", "audio"):
        build.add_argument("--" + key, type=Path)
    args = parser.parse_args(argv)
    setting = load(args.config).storage.collection
    if not setting:
        parser.error("Set storage.collection in your config file")
    folder = args.config.resolve().parent / Path(setting).expanduser()
    if args.action == "restore":
        transfer(args.folder, folder, restore=True)
    elif args.action == "export":
        transfer(folder, args.folder, restore=False)
        return
    with closing(connect(folder)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if args.action == "legacy":
                from airsweeper.web.gallery import migrate

                migrate(db, args.folder)
            elif args.action == "build":
                if args.survey or args.sensitive or args.listen:
                    from airsweeper.web.finds import collect

                    collect(db, args.survey, args.sensitive, args.listen, args.audio)
            elif args.action != "restore":
                edit(db, args.action, args.entry, args.value)
        from airsweeper.web.gallery import publish

        with db:
            db.execute("BEGIN IMMEDIATE")
            publish(db, folder / "site")


if __name__ == "__main__":
    main()
