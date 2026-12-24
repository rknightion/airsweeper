"""Persistent personal collection. Only the static site can be thrown away."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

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


def trim(db: sqlite3.Connection, slug: str) -> None:
    db.execute(
        """DELETE FROM examples WHERE id IN
        (SELECT id FROM examples WHERE slug=? AND pinned=0
        ORDER BY quality DESC,id LIMIT -1 OFFSET ?)""",
        (slug, LIMIT),
    )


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
        trim(db, dest)
    elif action in ("pin", "unpin"):
        if not db.execute(
            "UPDATE examples SET pinned=? WHERE slug=? AND id=?", (action == "pin", slug, value)
        ).rowcount:
            raise ValueError("Unknown example")
        trim(db, slug)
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
) -> None:
    db.execute(
        "INSERT INTO examples VALUES(?,?,?,?,?)", (key, slug, quality, pinned, json.dumps(details))
    )
    add_media(db, key, media)
    trim(db, slug)


def add_media(db: sqlite3.Connection, key: str, media: dict[str, tuple[str, bytes]]) -> None:
    """Fill missing roles without overwriting clips the owner already has."""
    for role, (ext, data) in media.items():
        db.execute(
            "INSERT INTO media VALUES(?,?,?,?,?) ON CONFLICT(example,role) DO NOTHING",
            (key, role, ext, hashlib.sha256(data).hexdigest(), data),
        )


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
