"""Signals that the receiver or something beside it seems to make, seen by comparing slices.

What leaks in behind the tuner stays at one distance from the tuned centre, wherever that is. The clock of a power
supply or a computer close by shows at many multiples of one frequency. Neither can be seen in a single slice. Chance
does both as well, above all where channels lie on a raster. So each result must be one that chance gives in fewer than
1 catalogue in 1,000, if signals were anywhere on a raster of 25 kHz. An offset must also be far more common than those
some multiple of 200 kHz away from it, which are at the same place on every usual raster.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import stats

from airsweeper.catalogue import Catalogue
from airsweeper.model import Certainty
from airsweeper.taxonomy import load

CHANCE = 1e-3
LEAST = 4  # slices
APART_HZ = 100_000  # slices whose centres are closer than this count once
RASTER_HZ = 25_000
SLACK_HZ = 1_500
WANDER = 3e-6  # of a clock, between two recordings
WIDEST_HZ = 200_000
LINE_HZ, LINE_DUTY = 10_000, 0.5  # what may be a harmonic of a clock
CLOCK_HZ = (5_000_000, 100_000_000)
MOST_LINES = 1_000
BESIDE_HZ, BESIDE = 200_000, 5  # the offsets to compare with, on each side


@dataclass(frozen=True, slots=True)
class Seen:
    """One nameless or doubtful signal in one recording."""

    signal: int
    centre_hz: int
    width_hz: int
    duty: float
    snr_db: float


@dataclass(frozen=True, slots=True)
class Tuned:
    """Everything of that kind in the recordings of one slice."""

    centre_hz: int
    usable_hz: int
    seen: tuple[Seen, ...]


@dataclass(frozen=True, slots=True)
class Suspect:
    kind: str  # "offset" or "harmonic"
    hz: int  # from the tuned centre, or of the clock
    slices: int  # in which it was seen
    of: int  # slices in which it could have been
    number: int = 0  # which harmonic

    def reason(self) -> str:
        where = f"{self.slices} of {self.of} slices"
        if self.kind == "offset":
            side = "above" if self.hz >= 0 else "below"
            return (
                f"It lies {abs(self.hz) / 1000:.1f} kHz {side} the tuned centre in {where}, so the receiver"
                " probably makes it"
            )
        return (
            f"It is {self.number} times {self.hz / 1e6:.4f} MHz, and other multiples of that are in {where}, so"
            " electronics nearby probably make it"
        )


def _crowd(slices: Sequence[Tuned], widest_hz: int) -> NDArray[np.float64]:
    """For each slice, the chance that one of its signals is at a given place."""
    out = []
    for one in slices:
        room = {}  # two signals on one channel take no more room than one
        for s in one.seen:
            if s.width_hz <= widest_hz:
                room[round(s.centre_hz / RASTER_HZ)] = max(RASTER_HZ, 1.25 * s.width_hz)
        out.append(min(0.95, sum(room.values()) / one.usable_hz))
    return np.array(out)


def _apart(slices: Sequence[Tuned]) -> list[Tuned]:
    """Slices tuned to nearly the same place are joined: a real signal is at nearly one offset in both.

    A signal heard in many recordings of a slice counts once, as it was at its strongest.
    """
    out: list[Tuned] = []
    for tuned in sorted(slices, key=lambda t: t.centre_hz):
        once = {s.signal: s for s in sorted(tuned.seen, key=lambda s: s.snr_db)}
        one = Tuned(tuned.centre_hz, tuned.usable_hz, tuple(once.values()))
        if out and one.centre_hz - out[-1].centre_hz < APART_HZ:
            if len(one.seen) > len(out[-1].seen):
                out[-1] = one
        else:
            out.append(one)
    return out


def offsets(slices: Sequence[Tuned]) -> dict[int, Suspect]:
    """Signals that keep their distance from the tuned centre."""
    slices = _apart(slices)
    if len(slices) < LEAST:
        return {}
    chance = _crowd(slices, WIDEST_HZ)
    half = np.array([one.usable_hz / 2 for one in slices])
    items = [
        (s.centre_hz - one.centre_hz, s.width_hz, n, s.signal)
        for n, one in enumerate(slices)
        for s in one.seen
        if s.width_hz <= WIDEST_HZ
    ]
    if not items:
        return {}
    items.sort()
    offset, width, index, _ = (np.array(column) for column in zip(*items, strict=True))
    found: dict[int, tuple[float, Suspect]] = {}

    def near(hz: float, wide: int) -> NDArray[np.intp]:
        """The signals of about this width at an offset."""
        slack = max(SLACK_HZ, 0.15 * wide)
        a, b = np.searchsorted(offset, [hz - slack, hz + slack + 1])
        return a + np.flatnonzero((width[a:b] <= 2.5 * wide) & (wide <= 2.5 * width[a:b]))

    for n in range(len(items)):
        alike = near(offset[n], width[n])
        shared = np.unique(index[alike])
        if shared.size < LEAST:
            continue
        could = half >= abs(offset[n])
        expected = float(chance[could].sum() - chance[index[n]])
        if stats.poisson.sf(shared.size - 2, max(expected, 1e-9)) * len(items) >= CHANCE:
            continue
        beside = [
            np.unique(index[near(hz, width[n])]).size
            for step in range(-BESIDE, BESIDE + 1)
            if step and abs(hz := offset[n] + step * BESIDE_HZ) <= half.max()
        ]
        if beside:  # their mean, and twice how unsure it is
            mean = float(np.mean(beside))
            expected = max(expected, mean + 2 * np.sqrt(mean / len(beside)))
        # Poisson's tail is never below that of the true sum of unequal chances
        tail = float(stats.poisson.sf(shared.size - 2, max(expected, 1e-9))) * len(items)
        if tail >= CHANCE:
            continue
        middle = round(float(np.median(offset[alike])))
        suspect = Suspect("offset", middle, int(shared.size), int(could.sum()))
        for at in alike.tolist():
            signal = items[at][3]
            if signal not in found or tail < found[signal][0]:
                found[signal] = (tail, suspect)
    return {signal: suspect for signal, (_, suspect) in found.items()}


def harmonics(slices: Sequence[Tuned], skip: Mapping[int, Suspect]) -> dict[int, Suspect]:
    """Steady lines at multiples of one clock."""
    slices = _apart(slices)
    lines = [
        (s.centre_hz, n, s.signal, s.snr_db)
        for n, one in enumerate(slices)
        for s in one.seen
        if s.width_hz <= LINE_HZ and s.duty >= LINE_DUTY and s.signal not in skip
    ]
    lines = sorted(sorted(lines, key=lambda x: -x[3])[:MOST_LINES])
    if len({line[1] for line in lines}) < LEAST:
        return {}
    steady = [
        Tuned(
            one.centre_hz,
            one.usable_hz,
            tuple(s for s in one.seen if s.width_hz <= LINE_HZ and s.duty >= LINE_DUTY),
        )
        for one in slices
    ]
    chance = _crowd(steady, LINE_HZ)
    centres = np.array([one.centre_hz for one in slices], float)
    half = np.array([one.usable_hz / 2 for one in slices])
    hz = np.array([line[0] for line in lines], float)
    index = np.array([line[1] for line in lines])
    low, high = CLOCK_HZ
    tests = sum(int(f / low) - int(f / high) for f in hz)
    found: dict[int, tuple[float, Suspect]] = {}
    # The highest line gives the clock most exactly, so each line is tried as the highest one.
    for n in range(len(lines) - 1, -1, -1):
        for number in range(max(LEAST, int(hz[n] / high) + 1), int(hz[n] / low) + 1):
            clock = hz[n] / number
            at = clock * np.arange(1, number)
            nearest = np.clip(np.searchsorted(centres, at), 1, len(slices) - 1)
            nearest -= at - centres[nearest - 1] < centres[nearest] - at
            covered = np.abs(at - centres[nearest]) <= half[nearest]
            if np.count_nonzero(covered) < LEAST - 1:
                continue
            at, where = at[covered], nearest[covered]
            slack = SLACK_HZ + WANDER * at
            a, b = np.searchsorted(hz, at - slack), np.searchsorted(hz, at + slack)
            hits = b > a
            seen = {int(k) for k in where[hits]} | {int(index[n])}
            if len(seen) < LEAST:
                continue
            # two multiples in one slice are two chances, but count as one slice
            tail = float(stats.poisson.sf(len(seen) - 2, max(float(chance[where].sum()), 1e-9)))
            tail *= tests
            if tail >= CHANCE:
                continue
            could = len({int(k) for k in where} | {int(index[n])})
            members = [(n, number)]
            numbers = np.rint(at / clock).astype(int)
            for first, stop, which in zip(a[hits], b[hits], numbers[hits], strict=True):
                members += [(k, int(which)) for k in range(first, stop)]
            for k, which in members:
                signal = lines[k][2]
                if signal not in found or tail < found[signal][0]:
                    suspect = Suspect("harmonic", round(clock), len(seen), could, which)
                    found[signal] = (tail, suspect)
    return {signal: suspect for signal, (_, suspect) in found.items()}


def suspects(catalogue: Catalogue) -> dict[int, Suspect]:
    """Signals, by id, that were probably made in or beside the receiver. Each radio is looked at alone."""
    taxonomy = load()
    known = {t for t in taxonomy if taxonomy[t].kind == "interference"}
    own = {t for t in taxonomy if taxonomy[t].kind == "artefact"}
    # what was measured to be a real signal is one, wherever it lies and however weak it was at other times
    confirmed = {
        row["signal"]
        for row in catalogue.rows(
            "SELECT signal, type FROM signal_type WHERE certainty >= ?", (int(Certainty.MEASURED),)
        )
        if row["type"] not in known | own
    }
    slices: dict[int, dict[tuple[int, int], list[Seen]]] = {}
    for row in catalogue.rows("SELECT DISTINCT radio, centre_hz, usable_hz FROM recording"):
        slices.setdefault(row["radio"], {})[row["centre_hz"], row["usable_hz"]] = []
    for row in catalogue.rows(
        "SELECT r.radio, r.centre_hz AS tuned, r.usable_hz, o.signal, o.centre_hz, o.low_hz,"
        " o.high_hz, o.duty, o.snr_db, o.type FROM observation o"
        " JOIN recording r ON r.id = o.recording"
        " WHERE o.inside = 0 AND o.teeth IS NULL AND o.signal IS NOT NULL"
    ):
        if row["signal"] not in confirmed and row["type"] not in own:
            slices[row["radio"]][row["tuned"], row["usable_hz"]].append(
                Seen(
                    row["signal"],
                    row["centre_hz"],
                    row["high_hz"] - row["low_hz"],
                    row["duty"],
                    row["snr_db"],
                )
            )
    out: dict[int, Suspect] = {}
    for radio in slices.values():
        tuned = [Tuned(centre, usable, tuple(seen)) for (centre, usable), seen in radio.items()]
        leaks = offsets(tuned)
        out |= harmonics(tuned, leaks) | leaks
    return out


def mark(catalogue: Catalogue) -> int:
    """Look at the whole catalogue and keep what is suspected of each signal. Gives how many there are."""
    found = suspects(catalogue)
    with catalogue.transaction():
        catalogue.db.execute("UPDATE signal SET suspect = NULL WHERE suspect IS NOT NULL")
        catalogue.db.executemany(
            "UPDATE signal SET suspect = ? WHERE id = ?",
            [(json.dumps(asdict(s)), signal) for signal, s in found.items()],
        )
    return len(found)
