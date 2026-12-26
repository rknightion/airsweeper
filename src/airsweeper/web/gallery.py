"""Import a static catalogue and publish a portable, offline site."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

from airsweeper.web.collection import (
    LEVELS,
    Identification,
    add_media,
    apply_import,
    example,
    identifier,
    policy,
    resolve,
    safe_slug,
)

ROLES = {
    "iq": ".sigmf-data",
    "clip": ".sigmf-data",
    "long": ".png",
    "burst": ".png",
    "eye": ".png",
    "thumb": ".png",
    "audio": ".mp3",
}
MEASUREMENTS = {
    "width_hz": ("Width", " Hz", 1),
    "occupied_hz": ("Occupied width", " Hz", 1),
    "snr_db": ("Signal strength", " dB", 1),
    "snr": ("Signal strength", " dB", 1),
    "level_db": ("Signal level", " dB", 1),
    "burst_s": ("Burst length", " ms", 1000),
    "repeat_s": ("Repeats every", " s", 1),
    "symbol_rate": ("Symbol rate", " symbols/s", 1),
    "duration_s": ("Duration", " s", 1),
    "seconds": ("Duration", " s", 1),
    "deviation_hz": ("Frequency deviation", " Hz", 1),
    "duty": ("Duty cycle", "%", 100),
    "carrier_fraction": ("Power in the carrier", "%", 100),
    "envelope_cv": ("Envelope variation", "", 1),
    "levels": ("Frequency levels", "", 1),
    "line_hz": ("Symbol rate line", " Hz", 1),
    "line_db": ("Strength of that line", " dB", 1),
    "waveform": ("Shape", "", 1),
    "modulation": ("Modulation", "", 1),
    "bursts": ("Bursts", "", 1),
    "encrypted": ("Encrypted", "", 1),
}


def legacy_media(root: Path, item: dict[str, Any]) -> dict[str, tuple[str, bytes]]:
    result = {}
    for role, suffix in ROLES.items():
        if not item.get(role) or (role == "audio" and item.get("encrypted")):
            continue
        path = (root / item[role]).resolve()
        path.relative_to(root)
        if path.suffix != suffix:
            raise ValueError("Unexpected media type")
        # A snapshot may precede its files. Retry missing roles next time,
        # keeping each SigMF pair together.
        try:
            data = path.read_bytes()
            if suffix == ".sigmf-data":
                meta = path.with_suffix(".sigmf-meta").resolve()
                meta.relative_to(root)
                result[role + "meta"] = (".sigmf-meta", meta.read_bytes())
        except FileNotFoundError:
            continue
        result[role] = (suffix, data)
    return result


def migrate(db: sqlite3.Connection, root: Path) -> None:
    root = root.resolve()
    for entry in json.loads((root / "index.json").read_text())["entries"]:
        original = safe_slug(entry["slug"])
        name = entry["name"]
        rule = policy(name)
        event = identifier("legacy", original)
        level = LEVELS.index(entry["certainty"])
        items = tuple(
            (identifier(original, item["iq"]), bool(item.get("encrypted")))
            for item in entry.get("examples", [])
            if item.get("iq")
        )
        action = apply_import(db, Identification(event, name, level, rule, original, items))
        if action in ("keep", "omit"):
            continue
        db.execute(
            """INSERT INTO entries(slug,name,category,band) VALUES(?,?,?,?)
               ON CONFLICT(slug) DO UPDATE SET name=excluded.name,
               category=excluded.category,band=excluded.band""",
            (original, name, entry["category"], ", ".join(entry["bands"])),
        )
        slug = resolve(db, original)
        method = " · ".join(" / ".join(str(v) for v in m[:3] if v) for m in entry["methods"])
        facts = {
            **entry["measurements"],
            "Range": entry["where"],
            "Frequencies (MHz)": ", ".join(str(f) for f, _ in entry["frequencies"]),
            "Alternatives": ", ".join(entry["alternatives"]),
        }
        db.execute(
            """INSERT INTO sightings VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET first=min(first,excluded.first),last=max(last,excluded.last),
            count=max(count,excluded.count),quality=max(quality,excluded.quality),
            certainty=excluded.certainty,hz=excluded.hz,method=excluded.method,
            measurements=excluded.measurements""",
            (
                event,
                slug,
                entry["first"],
                entry["last"],
                entry["count"],
                round(entry["frequencies"][0][0] * 1e6) if entry["frequencies"] else 0,
                level,
                entry["strength"],
                "Imported",
                method,
                json.dumps(facts),
            ),
        )
        if action == "strip media":
            continue
        for item in entry["examples"]:
            if not item.get("iq"):
                continue
            key = identifier(original, item["iq"])
            if db.execute("SELECT 1 FROM examples WHERE id=?", (key,)).fetchone():
                present = {
                    r[0] for r in db.execute("SELECT role FROM media WHERE example=?", (key,))
                }
                missing = {role: value for role, value in item.items() if role not in present}
                add_media(db, key, legacy_media(root, missing))
                continue
            details = {k: item.get(k) for k in ("f", "start", "snr", "burst_ms", "source")}
            if media := legacy_media(root, item):
                example(db, slug, key, item.get("snr") or 0, details, media, pinned=True)


def esc(value: object) -> str:
    return escape(str(value))


def certainty_label(level: str) -> str:
    return "unknown" if level == "unidentified" else level


def display_time(value: object) -> str:
    # Old catalogues can contain a date, a year or other text rather than a timestamp.
    if isinstance(value, str) and len(value) > 10:
        try:
            stamp = datetime.fromisoformat(value)
            stamp = stamp.astimezone(UTC) if stamp.tzinfo else stamp
            return stamp.replace(tzinfo=None).isoformat(sep=" ", timespec="seconds") + " UTC"
        except ValueError, OverflowError:
            pass
    return str(value)


def display_number(value: object, places: int = 3) -> str:
    if isinstance(value, float):
        return f"{value:.{places}f}".rstrip("0").rstrip(".")
    return str(value)


def measurement(key: str, value: object) -> str:
    label, unit, scale = MEASUREMENTS.get(key, (key.replace("_", " "), "", 1))
    if isinstance(value, bool):
        text = "Yes" if value else "No"
    elif isinstance(value, (int, float)):
        text = display_number(value * scale) + unit
    elif key == "waveform" and isinstance(value, list):
        text = ", ".join(str(shape).replace("_", " ") for shape in value)
    else:
        # Legacy measurements may already include their units.
        text = str(value)
    return f"<dt>{esc(label)}</dt><dd>{esc(text)}</dd>"


def page(title: str, body: str, up: str = "") -> str:
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>{esc(title)}</title>
<link rel="stylesheet" href="{up}collection.css"><main>
<header><a href="{up}index.html">Signal collection</a><button id="theme">Light / dark</button></header>
<h1>{esc(title)}</h1>{body}</main><script src="{up}collection.js"></script></html>"""


def put(path: Path, data: str | bytes) -> None:
    raw = data.encode() if isinstance(data, str) else data
    if path.exists() and path.read_bytes() == raw:
        return
    temp = path.with_suffix(path.suffix + ".new")
    temp.write_bytes(raw)
    temp.replace(path)


def plates(
    db: sqlite3.Connection, site: Path, slug: str, used: set[str]
) -> tuple[str, list[dict[str, Any]]]:
    blocks = []
    examples = []
    for row in db.execute(
        """SELECT e.*,w.silent FROM examples e LEFT JOIN withheld w ON w.id=e.id
           WHERE e.slug=? AND coalesce(w.hidden,0)=0 ORDER BY pinned DESC,quality DESC,e.id""",
        (slug,),
    ):
        key = safe_slug(row["id"])
        info = json.loads(row["details"])
        marker = info.pop("_preview", None)
        if row["silent"]:
            info.pop("demod", None)
        info.update(id=key, pinned=bool(row["pinned"]))
        parts = [
            f"<article><h3>{'Pinned' if row['pinned'] else 'Example'} <code>{key}</code></h3>",
            "<p>"
            + " · ".join(
                esc(
                    display_time(info[k])
                    if k == "start"
                    else display_number(info[k], 6 if k == "f" else 3)
                )
                + unit
                for k, unit in (
                    ("f", " MHz"),
                    ("start", ""),
                    ("snr", " dB"),
                    ("burst_ms", " ms"),
                    ("source", ""),
                    ("rate", " samples/s"),
                    ("seconds", " s"),
                    ("demod", ""),
                )
                if info.get(k) is not None
            )
            + "</p>",
        ]
        for role, ext, digest, data in db.execute(
            "SELECT role,extension,digest,data FROM media WHERE example=? ORDER BY role DESC",
            (key,),
        ):
            if role == "audio" and row["silent"]:
                continue
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("Damaged example " + key)
            if role not in (*ROLES, "iqmeta", "clipmeta") or ext not in (
                *ROLES.values(),
                ".sigmf-meta",
                ".wav",
            ):
                raise ValueError("Invalid media")
            path = f"media/{key}-{role.removesuffix('meta')}{ext}"
            put(site / path, data)
            used.add(path)
            info[role] = path
            if role == "audio":
                label = "Audio"
                if digest == marker:
                    info["preview"] = True
                    label = "Generated audio preview"
                    parts.append(f"<p>{label}</p>")
                parts.append(
                    f'<audio controls preload="none" src="../{path}" aria-label="{label} for example {key}"></audio>'
                )
            elif role in ("long", "burst", "eye"):
                label = {"long": "Whole channel", "burst": "Burst detail", "eye": "Eye diagram"}[
                    role
                ]
                if info.get("rate") and role != "eye":
                    label += f" · time runs left to right, frequency rises upwards over {float(info['rate']) / 1000:g} kHz"
                parts.append(
                    f'<figure><a href="../{path}"><img loading="lazy" src="../{path}" alt="{label}"></a><figcaption>{label}</figcaption></figure>'
                )
            elif role != "thumb":
                parts.append(
                    f'<a download href="../{path}">{"Burst" if role.startswith("clip") else "Channel"} {ext[1:]}</a> '
                )
        blocks.append("".join(parts) + "</article>")
        examples.append(info)
    return "".join(blocks), examples


def publish(db: sqlite3.Connection, site: Path) -> None:
    for sub in ("media", "e"):
        (site / sub).mkdir(parents=True, exist_ok=True)
    for asset in ("collection.css", "collection.js"):
        put(site / asset, (Path(__file__).parent / "static" / asset).read_bytes())
    used: set[str] = set()
    entries = []
    cards = []
    bands = set()
    for (slug,) in db.execute("SELECT slug FROM omitted"):
        put(
            site / "e" / (safe_slug(slug) + ".html"),
            page("Outside this collection", "This format is excluded.", "../"),
        )
    for row in db.execute("SELECT * FROM entries ORDER BY coalesce(corrected,name) COLLATE NOCASE"):
        slug = safe_slug(row["slug"])
        path = f"e/{slug}.html"
        if row["target"]:
            target = safe_slug(row["target"])
            put(
                site / path,
                page(
                    "Merged entry",
                    f'<meta http-equiv="refresh" content="0;url={target}.html"><a href="{target}.html">Continue</a>',
                    "../",
                ),
            )
            continue
        name = row["corrected"] or row["name"]
        first, last, count, low, high = db.execute(
            "SELECT min(first),max(last),sum(count),min(hz),max(hz) FROM sightings WHERE slug=?",
            (slug,),
        ).fetchone()
        best = db.execute(
            "SELECT * FROM sightings WHERE slug=? ORDER BY certainty DESC,quality DESC LIMIT 1",
            (slug,),
        ).fetchone()
        if best is None:
            moved = db.execute(
                "SELECT destination FROM reidentified WHERE slug=?", (slug,)
            ).fetchone()
            if moved:
                target = safe_slug(resolve(db, moved[0]))
                link = f'<a href="{target}.html">View the identified signal</a>'
                if row["corrected"] or row["note"]:
                    body = f"<blockquote>{esc(row['note'])}</blockquote>{link}"
                else:
                    body = f'<meta http-equiv="refresh" content="0;url={target}.html">{link}'
                put(site / path, page(name, body, "../"))
            else:
                put(site / path, page("Outside this collection", "This format is excluded.", "../"))
            continue
        certainty = LEVELS[best["certainty"]]
        band = row["band"]
        bands.add(band)
        where = f"{low / 1e6:.6f}" if low == high else f"{low / 1e6:.6f} to {high / 1e6:.6f}"
        summary = (
            f"{esc(band)} · {where} MHz · {certainty_label(certainty)} · heard {count:,} times"
        )
        identifications = db.execute(
            "SELECT DISTINCT source,certainty,method FROM sightings WHERE slug=? ORDER BY certainty DESC",
            (slug,),
        ).fetchall()
        methods = [
            f"{source} · {LEVELS[level]} · {method}" for source, level, method in identifications
        ]
        display_methods = [
            esc(f"{source} · {certainty_label(LEVELS[level])} · {method}")
            for source, level, method in identifications
        ]
        facts = json.loads(best["measurements"])
        if best["source"] != "Imported":
            facts["Frequencies (MHz)"] = ", ".join(
                f"{hz / 1e6:.6f} ({n})"
                for hz, n in db.execute(
                    "SELECT hz,sum(count) AS n FROM sightings WHERE slug=? GROUP BY hz ORDER BY n DESC LIMIT 30",
                    (slug,),
                )
            )
        hours = list(
            db.execute(
                """SELECT substr(first,12,2),sum(count) FROM sightings
            WHERE slug=? AND source!='Imported' GROUP BY substr(first,12,2) ORDER BY 1""",
                (slug,),
            )
        )
        activity = ""
        if hours:
            peak = max(n for _, n in hours)
            bars = "".join(
                f'<div>{esc(hour)}:00 <meter value="{n}" max="{peak}" aria-label="Sightings at {esc(hour)}:00 UTC"></meter> {n:,}</div>'
                for hour, n in hours
            )
            activity = f"<details><summary>Times heard by hour (UTC, individual sightings)</summary>{bars}</details>"
        details = "".join(measurement(k, v) for k, v in facts.items() if v is not None and v != "")
        earlier = "".join(
            f'<p><a href="{safe_slug(prior)}.html">Previous entry · {esc(label)}</a></p>'
            for prior, label in db.execute(
                """SELECT e.slug,coalesce(e.corrected,e.name)
                FROM reidentified r JOIN entries e ON e.slug=r.slug
                JOIN entries d ON d.slug=r.destination
                WHERE coalesce(d.target,d.slug)=? AND (e.corrected IS NOT NULL OR e.note!='')""",
                (slug,),
            )
        )
        pictures, examples = plates(db, site, slug, used)
        body = f"""<p>{summary}</p><p>{esc(display_time(first))} to {esc(display_time(last))}</p><p>Entry <code>{slug}</code></p>
<blockquote>{esc(row["note"])}</blockquote>{earlier}<h2>Identification</h2><p>{"<br>".join(display_methods)}</p>
{activity}<h2>Measurements</h2><dl>{details}</dl><h2>Examples</h2>{pictures or "<p>No clips kept.</p>"}"""
        put(site / path, page(name, body, "../"))
        thumb = next((x["thumb"] for x in examples if x.get("thumb")), None)
        image = f'<img loading="lazy" alt="" src="{thumb}">' if thumb else ""
        audio = any("audio" in x for x in examples)
        search = " ".join([row["name"], row["note"], *methods, slug, *map(str, facts.values())])
        cards.append(
            f'<a class="card" href="{path}" data-level="{certainty}" data-band="{esc(band)}" data-search="{esc(search)}" data-audio="{int(audio)}">{image}<strong>{esc(name)}</strong>{summary}{" · Audio" if audio else ""}</a>'
        )
        entries.append(
            {
                "slug": slug,
                "name": name,
                "category": row["category"],
                "band": band,
                "first": first,
                "last": last,
                "count": count,
                "certainty": certainty,
                "methods": methods,
                "measurements": facts,
                "examples": examples,
                "note": row["note"],
            }
        )
    controls = '<section><input type="search" aria-label="Search" placeholder="Search name, frequency, method…">'
    for key, values in (("level", LEVELS), ("band", sorted(bands))):
        controls += (
            f'<select id="{key}" aria-label="{key}"><option value="">All {key}s</option>'
            + "".join(
                f'<option value="{esc(v)}">{esc(certainty_label(v))}</option>'
                if key == "level"
                else f"<option>{esc(v)}</option>"
                for v in values
            )
            + "</select>"
        )
    controls += '<label><input type="checkbox" id="audio"> Audio</label></section><p id="total" aria-live="polite"></p>'
    put(site / "index.json", json.dumps({"entries": entries}, ensure_ascii=False))
    put(
        site / "index.html",
        page("Signals", controls + '<div class="grid">' + "".join(cards) + "</div>"),
    )
    manifest = site / "published.json"
    if manifest.exists():
        for stale in set(json.loads(manifest.read_text())) - used:
            if Path(stale).parent == Path("media"):
                (site / stale).unlink(missing_ok=True)
    put(manifest, json.dumps(sorted(used)))
