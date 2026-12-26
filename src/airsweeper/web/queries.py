"""Everything the page shows, read from the catalogue."""

from __future__ import annotations

import base64
import json
import sqlite3
from dataclasses import asdict
from functools import cache
from hashlib import sha256
from typing import Any

import numpy as np

from airsweeper import __version__, packs, reference
from airsweeper.catalogue import Catalogue
from airsweeper.config import Config
from airsweeper.detectors import detectors, missing_programs
from airsweeper.model import FOUND_BY, NAMED_BY
from airsweeper.quiet import slices
from airsweeper.receiver import Suspect
from airsweeper.sigmf import RecordingError, meta_path, read_meta
from airsweeper.storage import Folder, survey_path
from airsweeper.survey import Survey
from airsweeper.taxonomy import Quality, load

SORTS = {
    "frequency": "s.centre_hz",
    "strength": "s.best_snr_db DESC, s.centre_hz",
    "certainty": "s.certainty DESC, s.best_snr_db DESC",
    "visits": "s.visits DESC, s.centre_hz",
    "width": "s.width_hz DESC",
    "last": "s.last DESC, s.centre_hz",
}
LEVELS = ("unknown", "likely", "measured", "decoded")
METHODS = (  # how the observations of a signal were found, and what those with its name rest on
    " (SELECT group_concat(DISTINCT o.found) FROM observation o WHERE o.signal = s.id) AS found,"
    " (SELECT group_concat(DISTINCT o.basis) FROM observation o WHERE o.signal = s.id"
    " AND o.type = s.type) AS basis"
)
WEAK = "(s.type IS NULL AND s.best_snr_db < 10)"  # hardly any detector can name these


class NotFound(LookupError):
    pass


def _type(type_id: str | None) -> dict[str, Any] | None:
    if type_id is None:
        return None
    known = load()
    if type_id not in known:  # found by an older version
        return {"id": type_id, "label": type_id, "family": "", "kind": "signal"}
    item = known[type_id]
    return {"id": item.id, "label": item.label, "family": item.family, "kind": item.kind}


def _methods(ids: str | None, labels: dict[str, str]) -> list[dict[str, str]]:
    heard = (ids or "").split(",")
    return [{"id": key, "label": label} for key, label in labels.items() if key in heard]


class Queries:
    def __init__(self, folder: Folder, config: Config, plan: packs.BandPlan) -> None:
        self.folder = folder
        self.config = config
        self.catalogue = Catalogue(folder.catalogue, readonly=True)
        self.plan = plan

    def close(self) -> None:
        self.catalogue.close()

    def _rows(self, query: str, values: Any = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.catalogue.rows(query, values)]

    def status(self) -> dict[str, Any]:
        states = {
            row["state"]: row["count"]
            for row in self._rows("SELECT state, count(*) AS count FROM recording GROUP BY state")
        }
        latest = self._rows("SELECT * FROM pass ORDER BY id DESC LIMIT 1")
        current = None
        if latest:
            done = self._rows(
                "SELECT count(*) AS count FROM recording WHERE pass = ?", (latest[0]["id"],)
            )
            settings = json.loads(latest[0]["settings"])
            lengths = max(1, int(-(-settings["pass"]["seconds"] // 60)))
            current = {
                "name": latest[0]["name"],
                "started": latest[0]["started"],
                "finished": latest[0]["finished"],
                "recordings": done[0]["count"],
                "expected": settings["slices"] * settings["pass"]["visits"] * lengths,
            }
        made = self._rows(
            "SELECT count(*) AS count, coalesce(sum(synthetic), 0) AS synthetic FROM recording"
        )[0]
        counts = self._rows(
            f"SELECT certainty, {WEAK} AS weak, count(*) AS count FROM signal s GROUP BY 1, 2"
        )
        return {
            "version": __version__,
            "country": self.plan.country,
            "countries": packs.available(),
            "methods": {"found": FOUND_BY, "named": NAMED_BY},
            "synthetic": made["count"] > 0 and made["count"] == made["synthetic"],
            "parts": self._rows("SELECT * FROM status ORDER BY part"),
            "recordings": states,
            "signals": {
                "weak" if row["weak"] else LEVELS[row["certainty"]]: row["count"] for row in counts
            },
            "used_bytes": self.folder.used(),
            "free_bytes": self.folder.free(),
            "reserve_bytes": self.config.storage.reserve_gb * 1e9,
            "pass": current,
        }

    def _signal(self, row: dict[str, Any], heard: list[dict[str, Any]]) -> dict[str, Any]:
        band = self.plan.at(row["centre_hz"])
        return {
            "id": row["id"],
            "centre_hz": row["centre_hz"],
            "width_hz": row["width_hz"],
            "type": _type(row["type"]),
            "certainty": LEVELS[row["certainty"]],
            "disputed": bool(row["disputed"]),
            "first": row["first"],
            "last": row["last"],
            "visits": row["visits"],
            "best_snr_db": round(row["best_snr_db"], 1),
            "group": row["unknown_group"],
            "band": band.name if band else None,
            "hint": _type(row.get("hint")),
            "found_by": _methods(row["found"], FOUND_BY),
            "named_by": _methods(row["basis"], NAMED_BY),
            "suspect": Suspect(**json.loads(row["suspect"])).reason() if row["suspect"] else None,
            "also": [
                {
                    "type": _type(h["type"]),
                    "certainty": LEVELS[h["certainty"]],
                    "visits": h["visits"],
                }
                for h in heard
                if h["type"] != row["type"]
            ],
        }

    def signals(
        self,
        low: int = 0,
        high: int = 0,
        type_id: str = "",
        certainty: str = "",
        kind: str = "",
        group: int = 0,
        found: str = "",
        basis: str = "",
        sort: str = "frequency",
        limit: int = 500,
        offset: int = 0,
        check_prefix: bool = False,
    ) -> dict[str, Any]:
        where, values = ["1 = 1"], []
        if low:
            where.append("s.centre_hz + s.width_hz / 2 >= ?")
            values.append(low)
        if high:
            where.append("s.centre_hz - s.width_hz / 2 <= ?")
            values.append(high)
        known = load()
        if type_id == "weak":
            where.append(WEAK)
        elif not group and not (low and high and high - low <= 200_000):
            where.append(f"NOT {WEAK}")  # there are many; a closer look at a place shows them
        if type_id == "unknown":
            where.append("s.type IS NULL")
        elif type_id == "weak":
            pass
        elif type_id:
            ids = [t for t in known if known.is_a(t, type_id)] if type_id in known else [type_id]
            marks = ",".join("?" * len(ids))
            where.append(
                f"EXISTS (SELECT 1 FROM signal_type h WHERE h.signal = s.id AND h.type IN ({marks}))"
            )
            values += ids
        if certainty:
            where.append("s.certainty >= ?")
            values.append(LEVELS.index(certainty))
        if kind == "suspect":
            where.append("s.suspect IS NOT NULL")
        elif kind:
            ids = [t for t in known if known[t].kind == kind]
            unknown = " OR s.type IS NULL" if kind == "signal" else ""
            where.append(f"(s.type IN ({','.join('?' * len(ids))}){unknown})")
            values += ids
        if group:
            where.append("s.unknown_group = ?")
            values.append(group)
        if found:
            where.append(
                "EXISTS (SELECT 1 FROM observation o WHERE o.signal = s.id AND o.found = ?)"
            )
            values.append(found)
        if basis:
            where.append(
                "EXISTS (SELECT 1 FROM observation o WHERE o.signal = s.id AND o.type = s.type"
                " AND o.basis = ?)"
            )
            values.append(basis)
        condition = " AND ".join(where)
        order = f"{SORTS[sort]}, s.id"
        db = self.catalogue.db
        # The count, page and prefix must describe the same catalogue read.
        with db:
            db.execute("BEGIN")
            (count,) = self._rows(
                f"SELECT count(*) AS count FROM signal s WHERE {condition}", values
            )
            rows = self._rows(
                "SELECT s.*, (SELECT hint FROM observation o WHERE o.signal = s.id AND hint IS NOT NULL"
                f" LIMIT 1) AS hint, {METHODS} FROM signal s WHERE {condition}"
                f" ORDER BY {order} LIMIT ? OFFSET ?",
                (*values, limit, offset),
            )
            ids = [row["id"] for row in rows]
            heard: dict[int, list[dict[str, Any]]] = {}
            if ids:
                marks = ",".join("?" * len(ids))
                # The merge writes names in rank order, not in the index's type order.
                for item in self._rows(
                    f"SELECT * FROM signal_type WHERE signal IN ({marks}) ORDER BY signal, rowid",
                    ids,
                ):
                    heard.setdefault(item["signal"], []).append(item)
            prefix = None
            if check_prefix and offset <= count["count"]:
                digest = sha256()
                if offset:
                    preceding = db.execute(
                        f"SELECT s.id FROM signal s WHERE {condition} ORDER BY {order} LIMIT ?",
                        (*values, offset),
                    )
                    for (signal_id,) in preceding:
                        digest.update(f"{signal_id},".encode())
                before = digest.hexdigest()
                for signal_id in ids:
                    digest.update(f"{signal_id},".encode())
                prefix = {"before": before, "through": digest.hexdigest()}
        result = {
            "total": count["count"],
            "signals": [self._signal(row, heard.get(row["id"], [])) for row in rows],
        }
        if check_prefix:
            result["prefix"] = prefix
        return result

    def signal(self, signal_id: int) -> dict[str, Any]:
        rows = self._rows(
            "SELECT s.*, (SELECT hint FROM observation o WHERE o.signal = s.id AND hint IS NOT NULL"
            f" LIMIT 1) AS hint, {METHODS} FROM signal s WHERE id = ?",
            (signal_id,),
        )
        if not rows:
            raise NotFound("no such signal")
        row = rows[0]
        heard = self._rows("SELECT * FROM signal_type WHERE signal = ?", (signal_id,))
        observations = self._rows(
            "SELECT o.*, r.name AS recording_name, r.start, r.seconds, r.state FROM observation o"
            " JOIN recording r ON r.id = o.recording WHERE o.signal = ? ORDER BY r.start DESC LIMIT 200",
            (signal_id,),
        )
        evidence: dict[int, list[dict[str, Any]]] = {}
        content: dict[int, list[str]] = {}
        if observations:
            ids = [item["id"] for item in observations]
            marks = ",".join("?" * len(ids))
            for item in self._rows(
                f"SELECT * FROM evidence WHERE observation IN ({marks}) ORDER BY observation, id",
                ids,
            ):
                evidence.setdefault(item["observation"], []).append(
                    {
                        "detector": item["detector"],
                        "type": _type(item["type"]),
                        "certainty": LEVELS[item["certainty"]] if item["certainty"] else None,
                        "score": item["score"],
                        "facts": json.loads(item["facts"]),
                        "error": item["error"],
                    }
                )
            for item in self._rows(
                f"SELECT * FROM content WHERE observation IN ({marks}) ORDER BY observation, rowid",
                ids,
            ):
                content.setdefault(item["observation"], []).append(item["text"])
        half = row["width_hz"] // 2
        near = max(200_000, 2 * row["width_hz"])
        others = self.signals(row["centre_hz"] - near, row["centre_hz"] + near, limit=60)["signals"]
        band = self.plan.at(row["centre_hz"])
        known = load()
        country = self.config.country
        register = reference.register(country, self.folder.root / "reference")
        interference = row["type"] in known and known[row["type"]].kind != "signal"
        users = (
            register.possible_users(row["centre_hz"], row["type"], self.config.location)
            if register and not interference
            else []
        )
        return {
            **self._signal(row, heard),
            "description": known[row["type"]].description if row["type"] in known else None,
            "band_detail": _band(band) if band else None,
            "allocated_to": reference.allocations(country, row["centre_hz"]),
            "channel": packs.channel(country, row["centre_hz"]),
            "possible_users": [asdict(user) for user in users],
            "register_date": register.dated if register else None,
            "neighbours": [other for other in others if other["id"] != signal_id],
            "recordings": self.recordings(row["centre_hz"] - half, row["centre_hz"] + half)[
                "recordings"
            ],
            "observations": [
                {
                    "id": o["id"],
                    "recording": o["recording"],
                    "recording_name": o["recording_name"],
                    "start": o["start"],
                    "seconds": o["seconds"],
                    "samples_kept": o["state"] != "removed",
                    "low_hz": o["low_hz"],
                    "high_hz": o["high_hz"],
                    "centre_hz": o["centre_hz"],
                    "snr_db": round(o["snr_db"], 1),
                    "duty": round(o["duty"], 3),
                    "bursts": o["bursts"],
                    "type": _type(o["type"]),
                    "certainty": LEVELS[o["certainty"]],
                    "disputed": bool(o["disputed"]),
                    "examined": bool(o["examined"]),
                    "capped": bool(o["capped"]),
                    "found_by": FOUND_BY.get(o["found"]),
                    "named_by": NAMED_BY.get(o["basis"]),
                    "measurements": json.loads(o["measurements"]) if o["measurements"] else None,
                    "teeth": json.loads(o["teeth"]) if o["teeth"] else None,
                    "spans": json.loads(o["spans"])[:400],
                    "evidence": evidence.get(o["id"], []),
                    "content": content.get(o["id"], []),
                }
                for o in observations
            ],
        }

    def groups(self, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        rows = self._rows(
            "SELECT * FROM unknown_group ORDER BY size DESC, id LIMIT ? OFFSET ?", (limit, offset)
        )
        members: dict[int, list[dict[str, Any]]] = {}
        for item in self._rows(
            "SELECT id, centre_hz, unknown_group FROM signal WHERE unknown_group IS NOT NULL"
            " ORDER BY centre_hz"
        ):
            members.setdefault(item["unknown_group"], []).append(
                {"id": item["id"], "centre_hz": item["centre_hz"]}
            )
        total = self._rows("SELECT count(*) AS count FROM unknown_group")[0]["count"]
        alone = self._rows(
            "SELECT count(*) AS count FROM signal WHERE type IS NULL AND unknown_group IS NULL"
        )[0]["count"]
        return {
            "total": total,
            "ungrouped": alone,
            "groups": [
                {
                    "id": row["id"],
                    "size": row["size"],
                    "signature": json.loads(row["signature"]),
                    "signals": members.get(row["id"], []),
                }
                for row in rows
            ],
        }

    def _recording_rows(
        self, where: str, values: tuple[int | str, ...], *, limit: int, offset: int = 0
    ) -> list[dict[str, Any]]:
        rows = self._rows(
            "SELECT r.id, r.name, q.label AS radio, p.name AS pass, r.centre_hz, r.rate_hz, r.usable_hz,"
            " r.start, r.seconds, r.format, r.scale, r.gain, r.dropped, r.state, r.error, r.bytes,"
            " a.floor_db, a.clip, a.took_s, a.not_examined, a.turned_off, a.errors, a.code_version,"
            " (SELECT count(*) FROM observation o WHERE o.recording = r.id AND inside = 0) AS observations,"
            " (SELECT count(*) FROM observation o WHERE o.recording = r.id AND inside = 0"
            " AND type IS NOT NULL) AS named"
            " FROM recording r JOIN radio q ON q.id = r.radio LEFT JOIN pass p ON p.id = r.pass"
            f" LEFT JOIN analysis a ON a.recording = r.id WHERE {where}"
            " ORDER BY r.centre_hz, r.start LIMIT ? OFFSET ?",
            (*values, limit, offset),
        )
        for row in rows:
            row["turned_off"] = json.loads(row["turned_off"] or "[]")
            row["errors"] = json.loads(row["errors"] or "[]")
            row["samples_kept"] = row["state"] != "removed"
        return rows

    def recordings(
        self, low: int = 0, high: int = 0, state: str = "", limit: int = 500, offset: int = 0
    ) -> dict[str, Any]:
        where = (
            "(? = 0 OR r.centre_hz + r.usable_hz / 2 >= ?) AND (? = 0 OR r.centre_hz - r.usable_hz / 2 <= ?)"
            " AND (? = '' OR r.state = ?)"
        )
        values = (low, low, high, high, state, state)
        total = self._rows(f"SELECT count(*) AS count FROM recording r WHERE {where}", values)
        rows = self._recording_rows(where, values, limit=limit, offset=offset)
        return {"total": total[0]["count"], "recordings": rows}

    def recording(self, recording_id: int) -> dict[str, Any]:
        """Find one catalogue entry regardless of its place in the list."""
        if 0 < recording_id < 2**63:  # SQLite binds signed 64-bit integers.
            rows = self._recording_rows("r.id = ?", (recording_id,), limit=1)
            if rows:
                return rows[0]
        raise NotFound("no such recording")

    def bands(self, low: int, high: int) -> dict[str, Any]:
        return {
            "country": self.plan.country,
            "bands": [
                _band(band)
                for band in self.plan.bands
                if band.high_hz > low and (not high or band.low_hz < high)
            ],
        }

    def slices(self) -> dict[str, Any]:
        rows = self._rows(
            "SELECT q.label AS radio, r.centre_hz, r.usable_hz, count(*) AS visits,"
            " sum(r.seconds) AS seconds, avg(a.floor_db) AS floor_db, avg(r.gain) AS gain,"
            " max(a.clip) AS clip, sum(a.not_examined) AS not_examined, max(a.turned_off) AS turned_off"
            " FROM recording r JOIN radio q ON q.id = r.radio LEFT JOIN analysis a ON a.recording = r.id"
            " GROUP BY q.label, r.centre_hz, r.usable_hz ORDER BY r.centre_hz"
        )
        for row in rows:
            row["turned_off"] = json.loads(row["turned_off"] or "[]")
        return {"slices": rows}

    def quiet(self, recording: int) -> dict[str, Any]:
        """What the slice of a recording holds, and what could be missed there."""
        for one in slices(self.folder, self.catalogue, recording=recording):
            return {
                "verdict": one.verdict(),
                "recordings": one.recordings,
                "faint": [asdict(x) for x in one.faint],
            }
        raise NotFound("this recording has not been analysed")

    def spectrum(self, low: int, high: int, points: int) -> dict[str, Any]:
        """Highest and mean level over the floor. Newest recording of each radio and centre."""
        rows = self._rows(
            "SELECT q.label AS radio, r.name, r.centre_hz, r.usable_hz, max(r.start) FROM recording r"
            " JOIN radio q ON q.id = r.radio WHERE r.state NOT IN ('ready', 'preparing')"
            " GROUP BY q.label, r.centre_hz ORDER BY r.centre_hz"
        )
        if rows and not high:
            high = max(row["centre_hz"] + row["usable_hz"] // 2 for row in rows)
        if rows and not low:
            low = min(row["centre_hz"] - row["usable_hz"] // 2 for row in rows)
        edges = np.linspace(low, high, points + 1) if high > low else np.zeros(points + 1)
        out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for row in rows:
            half = row["usable_hz"] / 2
            if row["centre_hz"] + half < low or row["centre_hz"] - half > high:
                continue
            try:
                freqs, mean, top = _levels(str(survey_path(self.folder.root, row["name"])))
            except OSError, ValueError, KeyError:
                continue
            blank = np.full(points, np.nan, np.float32)
            means, tops = out.setdefault(row["radio"], (blank, blank.copy()))
            step = (high - low) / points
            inside = (freqs >= low) & (freqs < high)
            if step > freqs[1] - freqs[0]:
                place = ((freqs[inside] - low) / step).astype(int)
                np.fmax.at(means, place, mean[inside])
                np.fmax.at(tops, place, top[inside])
            else:  # fewer bins than points: draw between them
                centres = (edges[:-1] + edges[1:]) / 2
                place = np.flatnonzero((centres >= freqs[0]) & (centres <= freqs[-1]))
                means[place] = np.fmax(means[place], np.interp(centres[place], freqs, mean))
                tops[place] = np.fmax(tops[place], np.interp(centres[place], freqs, top))
        return {
            "low": low,
            "high": high,
            "points": points,
            "radios": [
                {"radio": radio, "mean_db": _numbers(means), "max_db": _numbers(tops)}
                for radio, (means, tops) in out.items()
            ],
        }

    def waterfall(self, recording: int, low: int, high: int, columns: int) -> dict[str, Any]:
        """Rows of time from top to bottom, in half-dB steps from 10 dB under the floor."""
        rows = self._rows("SELECT * FROM recording WHERE id = ?", (recording,))
        if not rows:
            raise NotFound("no such recording")
        path = survey_path(self.folder.root, rows[0]["name"])
        try:
            survey = Survey.load(path)
        except (OSError, ValueError, KeyError) as error:
            raise NotFound("this recording has not been prepared yet") from error
        first = survey.index(low) if low else survey.usable.start
        last = survey.index(high) + 1 if high else survey.usable.stop
        if last - first < 2:
            last = min(survey.freqs.size, first + 2)
            first = last - 2
        over = survey.waterfall_db[:, first:last].astype(np.float32) - survey.floor_db[first:last]
        count = min(columns, last - first)
        starts = np.linspace(0, last - first, count, endpoint=False).astype(int)
        over = np.maximum.reduceat(over, starts, axis=1)
        if over.shape[0] > 600:
            rows_at = np.linspace(0, over.shape[0], 600, endpoint=False).astype(int)
            over = np.maximum.reduceat(over, rows_at, axis=0)
        levels = np.clip(np.rint(2 * (over + 10)), 0, 255).astype(np.uint8)
        half = survey.bin_hz / 2
        try:
            meta = read_meta(meta_path(self.folder.recordings, rows[0]["name"]))
            gaps = [[at / meta.rate_hz, count / meta.rate_hz] for at, count in meta.gaps]
        except RecordingError:
            gaps = []
        return {
            "recording": recording,
            "low": float(survey.freqs[first] - half),
            "high": float(survey.freqs[last - 1] + half),
            "seconds": survey.seconds,
            "gaps": gaps,  # seconds from the start, and seconds that are missing there
            "rows": levels.shape[0],
            "columns": levels.shape[1],
            "step_db": 0.5,
            "zero": 20,
            "levels": base64.b64encode(levels.tobytes()).decode("ascii"),
        }

    def detectors(self) -> dict[str, Any]:
        known = load()
        by_type: dict[str, list[Any]] = {}
        for detector in detectors():
            for type_id in detector.types:
                by_type.setdefault(type_id, []).append(detector)
        counts = {
            row["type"]: row["count"]
            for row in self._rows("SELECT type, count(*) AS count FROM signal_type GROUP BY type")
        }
        out = []
        for type_id, item in known.items():
            quality = known.quality.get(type_id, Quality())
            mine = by_type.get(type_id, [])
            missing = sorted({program for d in mine for program in missing_programs(d)})
            out.append(
                {
                    "id": type_id,
                    "label": item.label,
                    "family": item.family,
                    "kind": item.kind,
                    "parent": item.parent,
                    "description": item.description,
                    "recognition": item.recognition,
                    "reason": item.reason,
                    "detectors": [d.name for d in mine],
                    "missing": missing,
                    "available": any(not missing_programs(d) for d in mine),
                    "experimental": quality.experimental,
                    "weak": quality.weak,
                    "tested": quality.tested,
                    "crosscheck": quality.crosscheck,
                    "heard": counts.get(type_id, 0),
                }
            )
        return {"types": out}


@cache
def _levels(path: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The averaged spectrum over the floor. A survey never changes, so it is read once."""
    with np.load(path, allow_pickle=False) as data:
        n = data["numbers"]
        size = data["mean_db"].size
        freqs = n[0] + (np.arange(size) - size // 2) * n[1] / size
        half = n[3] / 2
        keep = np.abs(freqs - n[0]) <= half
        floor = data["floor_db"]
        return (
            freqs[keep],
            (data["mean_db"] - floor)[keep].astype(np.float32),
            (data["max_db"] - floor)[keep].astype(np.float32),
        )


def _numbers(values: np.ndarray) -> list[float | None]:
    return [None if np.isnan(v) else round(float(v), 1) for v in values]


def _band(band: packs.Band) -> dict[str, Any]:
    return {
        "low_hz": band.low_hz,
        "high_hz": band.high_hz,
        "name": band.name,
        "types": [_type(t) for t in band.types],
        "raster_hz": band.raster_hz,
        "source": band.source,
    }


def meta_row(queries: Queries, recording: int) -> sqlite3.Row:
    rows = queries.catalogue.rows("SELECT * FROM recording WHERE id = ?", (recording,))
    if not rows:
        raise NotFound("no such recording")
    return rows[0]
