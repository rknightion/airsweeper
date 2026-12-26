"""Step 8: join observations of the same thing into signals, and group the unknown ones.

Signals and groups are derived data. They are worked out again from all observations, in frequency order, so the result
does not depend on the order in which recordings were analysed. A signal keeps its id when it is still the same one.
"""

from __future__ import annotations

import itertools
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from airsweeper.model import Certainty
from airsweeper.naming import shown_as
from airsweeper.taxonomy import Taxonomy, load

NEAR_HZ = 1500
NEAR_SHARE = 0.25
WIDTH_RATIO = 2.0
WIDE_GAP_HZ = 200_000


@dataclass(slots=True)
class _Group:
    observations: list[sqlite3.Row] = field(default_factory=list)
    centre: float = 0.0
    width: float = 0.0
    low: int = 0
    high: int = 0

    def add(self, row: sqlite3.Row) -> None:
        self.observations.append(row)
        sample = self.observations[-25:]
        self.centre = median(r["centre_hz"] for r in sample)
        self.width = median(r["high_hz"] - r["low_hz"] for r in sample)
        self.low = min(self.low or row["low_hz"], row["low_hz"])
        self.high = max(self.high, row["high_hz"])


def same(centre: float, width: float, other_centre: float, other_width: float) -> bool:
    """The rule for "the same signal heard again"."""
    small, large = sorted((max(width, 1.0), max(other_width, 1.0)))
    near = max(NEAR_HZ, NEAR_SHARE * small)
    # the measured width of a very narrow signal depends mostly on how strong it was
    return abs(centre - other_centre) <= near and (large <= WIDTH_RATIO * small or large <= 6000)


def _spacing(row: sqlite3.Row) -> float:
    teeth = json.loads(row["teeth"])
    return (teeth[-1] - teeth[0]) / max(1, round((teeth[-1] - teeth[0]) / _step(teeth)))


def _step(teeth: list[int]) -> float:
    return median(b - a for a, b in itertools.pairwise(teeth)) or 1.0


def _elsewhere(row: sqlite3.Row, group: _Group) -> bool:
    """Whether a hopper is another system: the lines of a comb go on past a recording, but a hopper has its own range."""
    if row["type"] != "hopping":
        return False
    shared = min(group.high, row["high_hz"]) - max(group.low, row["low_hz"])
    return shared < 0.5 * min(group.high - group.low, row["high_hz"] - row["low_hz"])


def cluster(rows: list[sqlite3.Row], taxonomy: Taxonomy) -> list[_Group]:
    narrow: list[_Group] = []
    wide: dict[str, list[_Group]] = {}
    combs: list[tuple[str, float, _Group]] = []
    for row in sorted(rows, key=lambda r: (r["centre_hz"], r["start"], r["id"])):
        kind = row["type"]
        if row["teeth"] and len(json.loads(row["teeth"])) > 2:
            spacing = _spacing(row)
            for other, step, group in combs:
                near = abs(step - spacing) <= 0.005 * spacing
                near = near and abs(group.centre - row["centre_hz"]) < 5e6
                if other == kind and near and not _elsewhere(row, group):
                    group.add(row)
                    break
            else:
                combs.append((kind, spacing, _Group()))
                combs[-1][2].add(row)
            continue
        if kind and taxonomy[kind].wide and row["certainty"] >= Certainty.MEASURED:
            limit = 1.15 * (taxonomy[kind].widths_hz or (0, 10_000_000))[1]
            for group in wide.setdefault(kind, []):
                low, high = min(group.low, row["low_hz"]), max(group.high, row["high_hz"])
                touching = row["low_hz"] <= group.high + WIDE_GAP_HZ
                if touching and high - low <= limit:
                    group.add(row)
                    break
            else:
                wide[kind].append(_Group())
                wide[kind][-1].add(row)
            continue
        centre, width = row["centre_hz"], row["high_hz"] - row["low_hz"]
        # same() uses the smaller width, so this observation alone bounds its reach.
        reach = max(NEAR_HZ, NEAR_SHARE * max(width, 1.0))
        teeth = bool(row["teeth"])
        best = None
        for group in reversed(narrow[-60:]):
            away = abs(group.centre - centre)
            if away > reach:
                continue
            # One or two lines cannot be matched by comb spacing. Keep
            # their aggregate separate from a radio on the same channel.
            if teeth != bool(group.observations[0]["teeth"]):
                continue
            if same(centre, width, group.centre, group.width) and (best is None or away < best[0]):
                best = (away, group)
        if best:
            best[1].add(row)
        else:
            narrow.append(_Group())
            narrow[-1].add(row)
    return narrow + [g for groups in wide.values() for g in groups] + [g for _, _, g in combs]


def _parents(db: sqlite3.Connection, taxonomy: Taxonomy) -> dict[int, int]:
    """How sure an observation named by settings was of its parent, by observation."""
    found: dict[int, int] = {}
    for kind in (key for key in taxonomy if taxonomy[key].settings):
        parent = taxonomy[kind].parent
        rows = db.execute(
            "SELECT o.id, max(e.certainty) FROM observation o JOIN evidence e ON e.observation = o.id"
            " WHERE o.type = ? AND e.type = ? GROUP BY o.id",
            (kind, parent),
        )
        most = Certainty.LIKELY if parent and taxonomy.experimental(parent) else Certainty.DECODED
        found.update((row[0], min(row[1], most)) for row in rows)
    return found


def _types(
    group: _Group, taxonomy: Taxonomy, parents: dict[int, int]
) -> list[tuple[str, int, int, str]]:
    """(type, certainty, visits, last heard), best first.

    Likely names count only when nothing better was heard. A visit named by its settings is a visit of the parent too,
    so the parent competes with all that is known of it, and gives its place to that name if it wins.
    """
    seen: dict[str, tuple[int, set[int], str]] = {}
    for row in group.observations:
        if row["type"] is None:
            continue
        heard = [(row["type"], row["certainty"])]
        parent = taxonomy[row["type"]].parent
        if parent and taxonomy[row["type"]].settings:
            heard.append((parent, max(row["certainty"], parents.get(row["id"], 0))))
        for kind, sure in heard:
            certainty, visits, last = seen.get(kind, (0, set(), ""))
            visits.add(row["recording"])
            seen[kind] = (max(certainty, sure), visits, max(last, row["start"]))
    better = {k for k, v in seen.items() if v[0] >= Certainty.MEASURED}
    exact = {k for k in seen if taxonomy[k].settings and taxonomy[k].parent in better}
    ranked = sorted(
        ((k, *seen[k]) for k in better | exact or seen),
        key=lambda item: (-item[1], -len(item[2]), item[0]),
    )
    if not ranked:
        return []
    main = shown_as(ranked[0][0], [item[0] for item in ranked], taxonomy)
    ranked.sort(key=lambda item: item[0] != main)
    return [(kind, certainty, len(visits), last) for kind, certainty, visits, last in ranked]


def recompute(db: sqlite3.Connection) -> None:
    taxonomy = load()
    rows = db.execute(
        "SELECT o.id, o.recording, o.signal, o.low_hz, o.high_hz, o.centre_hz, o.snr_db, o.type,"
        " o.certainty, o.disputed, o.teeth, r.start FROM observation o"
        " JOIN recording r ON r.id = o.recording WHERE o.inside = 0"
    ).fetchall()
    old = {
        row["id"]: row
        for row in db.execute("SELECT id, centre_hz, width_hz FROM signal").fetchall()
    }
    free = set(old)
    parents = _parents(db, taxonomy)
    db.execute("UPDATE signal SET unknown_group = NULL")
    db.execute("DELETE FROM unknown_group")
    by_place = sorted(old.values(), key=lambda row: row["centre_hz"])
    for group in cluster(rows, taxonomy):
        types = _types(group, taxonomy, parents)
        before = Counter(
            row["signal"] for row in group.observations if row["signal"] in free
        ).most_common(1)
        signal = before[0][0] if before else _match(group, by_place, free)
        first = min(row["start"] for row in group.observations)
        last = max(row["start"] for row in group.observations)
        main = types[0] if types else (None, 0, 0, "")
        names = {main[0]}
        if main[0] and taxonomy[main[0]].settings:  # it stands for its parent, disputes included
            names.add(taxonomy[main[0]].parent)
        values = (
            round(group.centre) if not _is_wide(group, taxonomy) else (group.low + group.high) // 2,
            round(group.width) if not _is_wide(group, taxonomy) else group.high - group.low,
            main[0],
            main[1],
            first,
            last,
            len({row["recording"] for row in group.observations}),
            max(row["snr_db"] for row in group.observations),
            int(any(r["disputed"] for r in group.observations if r["type"] in names)),
        )
        if signal is None:
            signal = db.execute(
                "INSERT INTO signal(centre_hz, width_hz, type, certainty, first, last, visits,"
                " best_snr_db, disputed) VALUES (?,?,?,?,?,?,?,?,?)",
                values,
            ).lastrowid
            assert signal is not None
        else:
            free.discard(signal)
            db.execute(
                "UPDATE signal SET centre_hz=?, width_hz=?, type=?, certainty=?, first=?, last=?,"
                " visits=?, best_snr_db=?, disputed=? WHERE id=?",
                (*values, signal),
            )
        db.execute("DELETE FROM signal_type WHERE signal = ?", (signal,))
        db.executemany(
            "INSERT INTO signal_type VALUES (?,?,?,?,?)", [(signal, *item) for item in types]
        )
        db.executemany(
            "UPDATE observation SET signal = ? WHERE id = ?",
            [(signal, row["id"]) for row in group.observations if row["signal"] != signal],
        )
    db.executemany("DELETE FROM signal WHERE id = ?", [(signal,) for signal in free])
    _group_unknown(db)


def _is_wide(group: _Group, taxonomy: Taxonomy) -> bool:
    kind = group.observations[0]["type"]
    return bool(kind and taxonomy[kind].wide)


def _match(group: _Group, by_place: list[sqlite3.Row], free: set[int]) -> int | None:
    for row in by_place:
        if row["centre_hz"] > group.centre + 5e6:
            break
        if row["id"] in free and same(group.centre, group.width, row["centre_hz"], row["width_hz"]):
            return row["id"]
    return None


def _close(first: float | None, second: float | None, ratio: float) -> bool:
    if not first or not second:
        return not first and not second
    return max(first, second) <= ratio * min(first, second)


def alike(first: dict[str, Any], second: dict[str, Any]) -> bool:
    """Whether two unknown signals look like the same kind of thing."""
    return (
        first["levels"] == second["levels"]
        and first["waveform"] == second["waveform"]
        and _close(first["occupied_hz"], second["occupied_hz"], 1.5)
        and _close(first["burst_s"], second["burst_s"], 1.5)
        and _close(first["deviation_hz"], second["deviation_hz"], 1.5)
        and _close(first["repeat_s"], second["repeat_s"], 1.2)
        and abs(first["envelope_cv"] - second["envelope_cv"]) <= 0.1
        and _close(first["line_hz"], second["line_hz"], 1.01)
    )


def _group_unknown(db: sqlite3.Connection) -> None:
    rows = db.execute(
        "SELECT s.id, o.measurements, max(o.snr_db) FROM signal s JOIN observation o"
        " ON o.signal = s.id WHERE s.type IS NULL AND o.measurements IS NOT NULL"
        " GROUP BY s.id ORDER BY s.centre_hz"
    ).fetchall()
    groups: list[tuple[dict[str, Any], list[int]]] = []
    for row in rows:
        signature = json.loads(row["measurements"])
        for other, members in groups:
            if alike(signature, other):
                members.append(row["id"])
                break
        else:
            groups.append((signature, [row["id"]]))
    for signature, members in groups:
        if len(members) < 2:
            continue
        done = db.execute(
            "INSERT INTO unknown_group(signature, size) VALUES (?, ?)",
            (json.dumps(signature), len(members)),
        )
        db.executemany(
            "UPDATE signal SET unknown_group = ? WHERE id = ?",
            [(done.lastrowid, member) for member in members],
        )
