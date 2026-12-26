"""What a slice holds beyond its single recordings, and how strong a signal could be there without being found.

A slice is never called empty. All its recordings are averaged, which shows steady signals far weaker than one recording
does. A burst does not gain from that, so its limit is that of a single recording. Do not use this to choose recordings
to delete: a slice with nothing in it may still hold bursts under the limit, and those that came at another time.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage

from airsweeper import diagnostics
from airsweeper.candidates import burst_limit_db
from airsweeper.catalogue import Catalogue
from airsweeper.storage import Folder, survey_path
from airsweeper.survey import Survey

SIGMA = 7.0  # of the averaged noise; a slice is about 10,000 boxes
AROUND = 61  # bins whose median is the level around a line
WIDTHS = (1, 2, 4, 8, 16)  # bins
CENTRE_BINS = 4  # the receiver's own spike
SURE = 1.3  # sigmas more, so that nine in ten at the limit are seen
LOSS_DB = 1.5  # a signal that falls between two bins or boxes
LINE_LOSS_DB = LOSS_DB + 1.8  # and a line lies in 1.5 bins of noise, because of the window
BURST_LOSS_DB = 1.5
CHANNEL_HZ = 12_500
BURST_S = 0.01


@dataclass(frozen=True, slots=True)
class Line:
    low_hz: int
    high_hz: int
    over_db: float  # over the noise in its own width


@dataclass(frozen=True, slots=True)
class Slice:
    radio: str
    low_hz: int
    high_hz: int
    recordings: int
    seconds: float
    heard: int  # signals that the single recordings showed
    faint: tuple[Line, ...]  # steady signals that only the average shows
    # The least level at which it would have been found, in dB over the noise in the signal's own width.
    carrier_db: float  # a steady signal narrower than a bin, over the noise in one bin
    steady_db: float  # a steady signal in a channel of 12.5 kHz
    burst_db: float  # one burst of 10 ms in such a channel, in any one of the recordings

    def verdict(self) -> str:
        if not np.isfinite([self.carrier_db, self.steady_db]).all():
            return f"{self.heard} found; too full to say what else it may hold"
        levels = (
            f"a steady carrier {self.carrier_db:+.0f} dB over the noise in 1.2 kHz, a steady"
            f" 12.5 kHz signal {self.steady_db:+.0f} dB, one 10 ms burst {self.burst_db:+.0f} dB"
        )
        if not self.heard and not self.faint:
            return f"nothing found above these levels: {levels}"
        parts = [f"{self.heard} found"] if self.heard else []
        if self.faint:
            lines = "1 faint line" if len(self.faint) == 1 else f"{len(self.faint)} faint lines"
            parts.append(f"{lines} that only the average shows, perhaps of a stronger signal")
        return f"{' and '.join(parts)}; nothing else above these levels: {levels}"


class Average:
    """Mean power over the floor of the recordings of a slice, which are added one by one and not kept.

    Each recording has its own floor, so a change of gain does no harm.
    """

    def __init__(self, first: Survey) -> None:
        self.shape = replace(first, waterfall_db=np.empty((0, 0), np.float16), bursts=None)
        self.total = np.zeros(first.freqs.size)
        self.seconds = 0.0
        self.burst_db = -np.inf  # the limit for one burst, in the worst of the recordings
        self.add(first)

    def add(self, survey: Survey) -> None:
        over = 10 ** ((survey.mean_db.astype(np.float64) - survey.floor_db) / 10)
        self.total += survey.seconds * over
        self.seconds += survey.seconds
        limit = burst_limit_db(survey, BURST_S, CHANNEL_HZ) + BURST_LOSS_DB
        self.burst_db = max(self.burst_db, limit)


def _spread(values: NDArray[np.float64]) -> float:
    return 1.4826 * float(np.median(np.abs(values - np.median(values))))


def measure(
    average: Average, taken: Sequence[tuple[int, int]]
) -> tuple[tuple[Line, ...], float, float]:
    """Lines that only the average shows, and the limits for a carrier and a steady signal."""
    first = average.shape
    over = average.total / average.seconds
    over = over / ndimage.median_filter(over, AROUND, mode="nearest") - 1.0
    free = np.zeros(over.size, bool)
    free[first.usable] = True
    middle = over.size // 2
    free[middle - CENTRE_BINS : middle + CENTRE_BINS + 1] = False
    for low, high in taken:
        free[max(0, first.index(low) - 2) : first.index(high) + 3] = False
    spreads: dict[int, float] = {}
    boxes: list[tuple[float, int, int, float]] = []  # score, first and last bin, excess
    sums = np.concatenate([[0.0], np.cumsum(over)])
    blocked = np.concatenate([[0], np.cumsum(~free)])
    for wide in WIDTHS:
        mean = (sums[wide:] - sums[:-wide]) / wide
        clear = blocked[wide:] == blocked[:-wide]
        if clear.sum() < 100:
            continue
        around = float(np.median(mean[clear]))
        spreads[wide] = max(1e-6, _spread(mean[clear]))
        score = (mean - around) / spreads[wide]
        for at in np.flatnonzero(clear & (score > SIGMA)).tolist():
            boxes.append((float(score[at]), at, at + wide, float(mean[at] - around)))
    lines: list[Line] = []
    half = first.bin_hz / 2
    used = np.zeros(over.size + 1, bool)
    for _, a, b, excess in sorted(boxes, reverse=True):
        if used[max(0, a - 2) : b + 2].any():
            continue
        used[a:b] = True
        level = 10 * float(np.log10(excess))
        lines.append(Line(round(first.freqs[a] - half), round(first.freqs[b - 1] + half), level))

    def limit(wide: int, loss_db: float) -> float:
        if wide not in spreads:  # so full that nothing can be said of the rest
            return float("inf")
        return 10 * float(np.log10((SIGMA + SURE) * spreads[wide])) + loss_db

    found = tuple(sorted(lines, key=lambda x: x.low_hz))
    return found, limit(1, LINE_LOSS_DB), limit(8, LOSS_DB)


def slices(
    folder: Folder, catalogue: Catalogue, low_hz: int = 0, high_hz: int = 0, recording: int = 0
) -> Iterator[Slice]:
    """Each slice in a range, or the slice of one recording. Only recordings that were analysed count."""
    rows = catalogue.rows(
        "SELECT r.id, r.name, q.label, r.radio, r.centre_hz, r.rate_hz, r.usable_hz FROM recording r"
        " JOIN radio q ON q.id = r.radio JOIN analysis a ON a.recording = r.id"
        " WHERE r.centre_hz + r.usable_hz / 2 > ? AND (? = 0 OR r.centre_hz - r.usable_hz / 2 < ?)"
        " AND (? = 0 OR EXISTS (SELECT 1 FROM recording x WHERE x.id = ? AND x.radio = r.radio"
        " AND x.centre_hz = r.centre_hz AND x.rate_hz = r.rate_hz AND x.usable_hz = r.usable_hz))"
        " ORDER BY r.centre_hz, r.radio, r.rate_hz, r.usable_hz, r.start",
        (low_hz, high_hz, high_hz, recording, recording),
    )
    key = lambda row: tuple(row[k] for k in ("centre_hz", "radio", "rate_hz", "usable_hz"))
    for _, group in itertools.groupby(rows, key):
        members = list(group)
        average, ids = None, []
        for row in members:
            try:
                with (
                    diagnostics.operation(row["name"] + ".sigmf-meta", diagnostics.token()) as op,
                    diagnostics.phase("load"),
                ):
                    made = Survey.load(
                        survey_path(folder.root, row["name"]), include_waterfall=False
                    )
                    if op:
                        op.seconds = made.seconds
            except OSError, ValueError, KeyError:
                diagnostics.log("skip", "DamagedInput")
                continue
            if average is None:
                average = Average(made)
            elif made.freqs.size == average.total.size:
                average.add(made)
            else:
                continue
            ids.append(row["id"])
        if average is None:
            continue
        marks = ",".join("?" * len(ids))
        seen = catalogue.rows(
            "SELECT signal, low_hz, high_hz FROM observation WHERE inside = 0"
            f" AND recording IN ({marks})",
            ids,
        )
        faint, carrier, steady = measure(average, [(o["low_hz"], o["high_hz"]) for o in seen])
        half = members[0]["usable_hz"] // 2
        yield Slice(
            radio=members[0]["label"],
            low_hz=members[0]["centre_hz"] - half,
            high_hz=members[0]["centre_hz"] + half,
            recordings=len(ids),
            seconds=average.seconds,
            heard=len({o["signal"] for o in seen}),
            faint=faint,
            carrier_db=carrier,
            steady_db=steady,
            burst_db=average.burst_db,
        )
