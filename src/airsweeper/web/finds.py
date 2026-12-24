"""Read observations, sensitive scan exports and private listen events without message contents."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from airsweeper import taxonomy
from airsweeper.model import FOUND_BY, NAMED_BY
from airsweeper.sigmf import RecordingError, meta_path
from airsweeper.web.collection import (
    LEVELS,
    LIMIT,
    Identification,
    add_media,
    apply_import,
    example,
    identifier,
    policy,
    resolve,
)
from airsweeper.web.plates import render


@dataclass
class Find:
    key: str
    kind: str
    hz: int
    start: str
    width: int
    level: int
    quality: float
    source: str
    method: str
    facts: dict[str, Any]
    recording: Path | None
    offset: float = 0
    count: int = 1
    encrypted: bool = False
    audio: Path | None = None
    call: bool = False


def timestamp(value: str, offset: float = 0) -> str:
    when = datetime.fromisoformat(value)
    if not when.tzinfo:
        when = when.replace(tzinfo=UTC)
    return (when.astimezone(UTC) + timedelta(seconds=offset)).isoformat(timespec="microseconds")


def survey(path: Path) -> Iterator[Find]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        # One observation can have several detectors. Any positive flag wins,
        # and no flag is distinct from a detector reporting clear traffic.
        for r in db.execute("""SELECT o.*,r.start,r.name,
            (SELECT max(CASE json_type(e.facts,'$.encrypted')
                WHEN 'true' THEN 1 WHEN 'false' THEN 0 END) FROM evidence e
             WHERE e.observation=o.id) AS encrypted
            FROM observation o JOIN recording r ON r.id=o.recording
            WHERE o.inside = 0 ORDER BY o.snr_db DESC"""):
            spans = json.loads(r["spans"])
            offset = spans[0][0] if spans else 0
            facts = json.loads(r["measurements"] or "{}")
            if r["encrypted"] is not None:
                facts["encrypted"] = bool(r["encrypted"])
            facts.update(duty=r["duty"], bursts=r["bursts"], snr_db=r["snr_db"])
            method = NAMED_BY.get(r["basis"]) or FOUND_BY.get(r["found"], "Energy above noise")
            yield Find(
                identifier(
                    "observation", r["name"], r["centre_hz"], offset, r["low_hz"], r["high_hz"]
                ),
                r["type"] or "unidentified",
                r["centre_hz"],
                timestamp(r["start"], offset),
                r["high_hz"] - r["low_hz"],
                r["certainty"],
                r["snr_db"],
                "Sensitive scan" if r["found"] in ("scan", "fold") else "Survey",
                method,
                facts,
                meta_path(path.parent / "recordings", r["name"]),
                offset,
                encrypted=r["encrypted"] == 1,
            )


def metadata(root: Path, name: str | None) -> Path | None:
    if not name:
        return None
    return root / (
        name.removesuffix(".zst").removesuffix(".sigmf-data").removesuffix(".sigmf-meta")
        + ".sigmf-meta"
    )


def sensitive(folder: Path) -> Iterator[Find]:
    for path in sorted(folder.glob("*.json")):
        scan = json.loads(path.read_text())
        if scan.get("stage") in ("term", "amp"):
            continue
        for item in scan.get("finds", []):
            if "f" not in item:
                continue
            shape = item.get("shape") or {}
            clip = metadata(folder, item.get("clip"))
            use_clip = bool(clip and clip.is_file())
            hz = round(item["f"] * 1e6)
            width = round((shape.get("obw_khz") or item.get("width_khz") or 0) * 1000)
            level = item.get("certainty")
            offset = item.get("offset_s") or 0
            yield Find(
                identifier(
                    "weak", scan["start"], scan.get("recording"), hz, offset, item.get("radio")
                ),
                item.get("type") or "unidentified",
                hz,
                timestamp(scan["start"], offset),
                width,
                LEVELS.index(level) if level in LEVELS else 0,
                item.get("best_db") or item.get("level_db") or 0,
                "Sensitive scan",
                item.get("method") or "Measured shape",
                {
                    "burst_s": (item.get("burst_ms") or 0) / 1000,
                    "repeat_s": item.get("period_s"),
                    "symbol_rate": item.get("baud"),
                },
                clip if use_clip else metadata(folder, scan.get("recording")),
                0 if use_clip else offset,
                item.get("count") or 1,
                bool(item.get("encrypted")),
            )


def listen(path: Path, audio: Path | None) -> Iterator[Find]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        location = "r.path"
        join = ""
        if "recording_identity" in tables:
            location = "coalesce(i.location,r.path)"
            join = "LEFT JOIN recording_identity i ON i.recording=r.id"
        for table, columns in (
            ("calls", "encrypted,mp3,status,t.seconds"),
            ("messages", "encrypted,passed,check_kind,snr"),
            (
                "observations",
                (
                    "width_hz,level_db,duration_s,symbol_rate,modulation,deviation_hz,"
                    "json_extract(t.fields,'$.encrypted') AS encrypted"
                ),
            ),
        ):
            if table not in tables:
                continue
            offset = (
                "t.sample_offset"
                if db.execute("SELECT user_version FROM pragma_user_version").fetchone()[0] >= 2
                else "NULL"
            )
            for row in db.execute(f"""SELECT t.event_key,t.utc,t.frequency_hz,t.protocol,{columns},
              {offset} AS sample,r.rate,r.start,{location} AS file FROM {table} t
              JOIN recordings r ON t.recording=r.id {join}"""):
                r = dict(row)
                if r.get("status") == "failed":
                    continue
                encrypted = str(r["encrypted"]).lower() not in ("", "none", "0", "false")
                call = table == "calls"
                checked = r.get("passed") == 1 and bool(r.get("check_kind"))
                sound = None
                if r.get("mp3") and not encrypted:
                    file = Path(r["mp3"])
                    sound = audio / file.name if audio else path.parent / file
                facts = {
                    k: r[k]
                    for k in (
                        "seconds",
                        "duration_s",
                        "symbol_rate",
                        "modulation",
                        "deviation_hz",
                        "snr",
                        "level_db",
                    )
                    if r.get(k) is not None
                }
                if r["encrypted"] is not None:
                    facts["encrypted"] = encrypted
                seconds = (
                    r["sample"] / r["rate"]
                    if r["sample"] is not None and r["rate"]
                    else (
                        datetime.fromisoformat(timestamp(r["utc"]))
                        - datetime.fromisoformat(timestamp(r["start"]))
                    ).total_seconds()
                    if r["start"]
                    else 0
                )
                yield Find(
                    identifier(table, r["event_key"]),
                    r["protocol"],
                    r["frequency_hz"],
                    timestamp(r["utc"]),
                    round(r.get("width_hz") or 0),
                    3 if checked else 2,
                    r.get("snr") or r.get("level_db") or r.get("seconds") or 0,
                    "Listen " + table,
                    r["check_kind"] if checked else "Call" if call else "Signal measurement",
                    facts,
                    metadata(path.parent, r["file"]),
                    max(0, seconds),
                    encrypted=encrypted,
                    audio=sound,
                    call=call,
                )


def add(db: sqlite3.Connection, f: Find) -> None:
    kind = f.kind.casefold().strip().replace("_", "-")
    types = taxonomy.load()
    known = types.get(kind)
    name = known.label if known else f.kind
    rule = policy(kind + " " + name)
    if known and types.is_a(kind, "mobile-network"):
        rule = "metadata"
    band = next(
        (
            label
            for edge, label in ((3e6, "LF / MF"), (30e6, "HF"), (300e6, "VHF"), (3e9, "UHF"))
            if f.hz < edge
        ),
        "Microwave",
    )
    shape = None
    if kind in ("unknown", "unidentified", ""):
        shape = (
            round(math.log2(max(1, f.width))),
            round(math.log2(max(0.001, f.facts.get("burst_s") or 0))),
        )
        name = f"Unidentified · {2 ** shape[0]} Hz · {2 ** shape[1] * 1000:g} ms"
        f.level = 0
    slug = identifier(kind, band, shape)
    f.facts["width_hz"] = f.width or None
    action = apply_import(
        db, Identification(f.key, name, f.level, rule, items=((f.key, f.encrypted),))
    )
    if action in ("keep", "omit"):
        return
    previous = db.execute(
        "SELECT slug FROM sightings WHERE id=? UNION ALL SELECT slug FROM examples WHERE id=?",
        (f.key, f.key),
    ).fetchone()
    db.execute(
        "INSERT OR IGNORE INTO entries(slug,name,category,band) VALUES(?,?,?,?)",
        (slug, name, known.kind if known else "signal", band),
    )
    slug = resolve(db, slug)
    if not previous or previous["slug"] != slug:
        db.execute("DELETE FROM reidentified WHERE slug=?", (slug,))
    db.execute("UPDATE examples SET quality=max(quality,?) WHERE id=?", (f.quality, f.key))
    if previous and previous["slug"] != slug:
        old = previous["slug"]
        db.execute("UPDATE examples SET slug=? WHERE id=?", (slug, f.key))
        apply_import(db, trim_slug=slug)
        db.execute("UPDATE sightings SET slug=? WHERE id=?", (slug, f.key))
        if not db.execute("SELECT 1 FROM sightings WHERE slug=?", (old,)).fetchone():
            # Unlike a manual merge, this pointer applies only to an empty
            # page. Future sightings can still belong to the original group.
            db.execute("INSERT OR REPLACE INTO reidentified VALUES(?,?)", (old, slug))
    db.execute(
        """INSERT INTO sightings VALUES(?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET certainty=excluded.certainty,method=excluded.method,
           measurements=excluded.measurements,count=max(count,excluded.count),
           quality=max(quality,excluded.quality)""",
        (
            f.key,
            slug,
            f.start,
            f.start,
            f.count,
            f.hz,
            f.level,
            f.quality,
            f.source,
            f.method,
            json.dumps(f.facts),
        ),
    )
    if action == "strip media":
        return
    update_example(db, slug, f, kind)


def update_example(db: sqlite3.Connection, slug: str, f: Find, kind: str) -> None:
    existing = db.execute("SELECT details,pinned FROM examples WHERE id=?", (f.key,)).fetchone()
    if not existing:
        threshold = db.execute(
            "SELECT quality FROM disposable WHERE slug=? ORDER BY quality DESC LIMIT 1 OFFSET ?",
            (slug, LIMIT - 1),
        ).fetchone()
        if threshold and threshold[0] >= f.quality:
            return
    roles = (
        dict(db.execute("SELECT role,digest FROM media WHERE example=?", (f.key,)))
        if existing
        else {}
    )
    details = json.loads(existing["details"]) if existing else {}
    # The digest ties provenance to the generated bytes. A hand-added WAV
    # must survive even if it replaced a preview under the same role.
    preview = bool(roles.get("audio") and roles["audio"] == details.get("_preview"))
    can_replace = preview and existing and not existing["pinned"]
    recording = (
        f.audio
        if (
            not f.encrypted
            and ("audio" not in roles or can_replace)
            and f.audio
            and f.audio.suffix == ".mp3"
            and f.audio.is_file()
            and f.audio.stat().st_size
        )
        else None
    )
    details.update(
        {
            "f": f.hz / 1e6,
            "start": f.start,
            "source": f.source,
            "snr": f.facts.get("snr_db", f.facts.get("snr")),
        }
    )
    media = {}
    sound = (
        not f.encrypted
        and "audio" not in roles
        and not recording
        and (not f.call or kind in ("am", "fm", "nfm", "nfm-voice", "am-voice"))
    )
    if (
        ("iq" not in roles or sound or (f.facts.get("symbol_rate") and "eye" not in roles))
        and f.recording
        and f.recording.is_file()
    ):
        try:
            media = render(
                f.recording,
                f.hz,
                f.width or 12500,
                f.offset,
                details,
                sound=sound,
                am=kind.startswith("am-") or kind == "am",
                baud=f.facts.get("symbol_rate") or 0,
            )
        except RecordingError, FileNotFoundError:
            # A retained metadata file can outlive the original samples.
            if any(
                f.recording.with_suffix(ext).exists() for ext in (".sigmf-data", ".sigmf-data.zst")
            ):
                raise
    if recording:
        data = recording.read_bytes()
        if can_replace:
            digest = hashlib.sha256(data).hexdigest()
            db.execute(
                "UPDATE media SET extension='.mp3',digest=?,data=? WHERE example=? AND role='audio'",
                (digest, data, f.key),
            )
            db.execute("INSERT OR REPLACE INTO generated VALUES(?,'audio',?)", (f.key, digest))
        else:
            media["audio"] = (".mp3", data)
    if "audio" in media and media["audio"][0] == ".wav":
        details["_preview"] = hashlib.sha256(media["audio"][1]).hexdigest()
    elif recording or not preview:
        details.pop("_preview", None)
        details.pop("demod", None)
    if existing:
        add_media(db, f.key, media, automatic=True)
        encoded = json.dumps(details)
        if existing["details"] != encoded:
            db.execute("UPDATE examples SET details=? WHERE id=?", (encoded, f.key))
    elif media:
        example(db, slug, f.key, f.quality, details, media, automatic=True)


def collect(
    db: sqlite3.Connection,
    survey_db: Path | None,
    weak: Path | None,
    store: Path | None,
    audio: Path | None,
) -> None:
    if survey_db:
        for item in survey(survey_db):
            add(db, item)
    if weak:
        if not weak.is_dir():
            raise NotADirectoryError(weak)
        for item in sensitive(weak):
            add(db, item)
    if store:
        for item in listen(store, audio):
            add(db, item)
