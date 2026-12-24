"""Step 3: find where in frequency and time there is more than noise."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage, optimize, special, stats

from airsweeper.model import Candidate, Span, shared_time
from airsweeper.survey import GROUP, LOWEST_DB, OVERLAPPED, UNDER, Survey

STEADY_DB = 3.0  # mean over the floor
LINE_DB = 0.8  # one bin over its neighbours
PEAK_DB = 5.0  # mean of the strongest 1% of rows over the floor
JOIN_BINS = 5
SPLIT_HZ = 20_000
SPLIT_DB = 8.0
GROW_DB = 4.0
CORE_DB = 20.0
COMPANION_HZ, TOUCH_HZ = 60_000, 3000
WHOLE_DB = 10  # splashes around a strong burst are weaker than this
TONES_HZ = 10_000  # largest gap between the tones of one signal
HUMPS_DB = 3.0
CLICK_HZ, CLICK_S = 15_000, 0.008
EDGE_HZ = 5_000
MAX_SPANS = 2000
MAX_CANDIDATES = 6000
# The scan for weak bursts looks through boxes of many lengths and widths.
SCAN_ROWS = (1, 2, 4, 8, 16, 32, 64)  # rows of the burst map (2 ms) and of the waterfall (100 ms)
SCAN_CELLS = (1, 2, 4, 8, 16, 32)  # columns of the burst map, up to about 150 kHz
SCAN_BINS = (1, 2, 4, 8, 16)  # bins of the waterfall, up to about 20 kHz
SCAN_LEAST = 4  # cells in a box; in fewer, the search cell by cell sees more
SCAN_SIGMA = 9.0  # noise alone needs 6; the rest is for receivers, whose floor is never quite even
AROUND_HZ = 490_000  # a box is compared with this much of the spectrum at the same moment
BESIDE = 2.5  # how much higher the bar is beside a steady line, which wanders
BESIDE_DB = 0.35  # a line this far out of its neighbours counts, though it is too weak to report
SKIRT = 100.0  # a signal this much stronger lifts its surroundings while it is on air
SCAN_CLIP = 100.0  # power over the floor above which a cell counts no further
SCAN_CHUNK = 1024  # rows of the burst map in memory at a time
SCAN_KEPT = 5000  # boxes kept from one scale in one chunk
STEP_POWER = 10.0 ** ((np.arange(256) - UNDER) / 20.0)  # burst map step to power over the floor
HALF_DB = np.maximum(
    STEP_POWER, 1.0
)  # the same, with everything under the floor counted as the floor

# Neighbouring bins behind a Hann window are partly the same noise, so four bins count for fewer.
_ALIKE = np.array([1.0, 2 / 3, 1 / 6, 0.0])
_WEIGHTS = np.linalg.eigvalsh(_ALIKE[np.abs(np.subtract.outer(np.arange(4), np.arange(4)))])
_INDEPENDENT = float(_WEIGHTS.sum() ** 2 / (_WEIGHTS**2).sum())


type _Area = tuple[float, float, float, float]  # first and last row, first and last column


@dataclass(frozen=True, slots=True)
class _Patch:
    low: int  # columns of the burst map
    high: int
    start: int  # rows
    stop: int
    power: float
    weak: bool = False  # only the scan for weak bursts saw it


def noise_tail(ratio: float, averages: float) -> float:
    """Chance that a cell of noise exceeds ratio times its mean.

    A cell is a weighted sum of exponential variables, for which a saddle-point formula is accurate far into the tail.
    """
    weights = _WEIGHTS / (averages * GROUP)

    def slope(s: float) -> float:
        return float(averages * np.sum(weights / (1 - weights * s))) - ratio

    s = float(optimize.brentq(slope, 1e-9, (1 - 1e-12) / weights.max()))
    cumulant = -averages * float(np.sum(np.log1p(-weights * s)))
    curve = averages * float(np.sum((weights / (1 - weights * s)) ** 2))
    w = float(np.sqrt(2 * (s * ratio - cumulant)))
    u = s * float(np.sqrt(curve))
    return float(stats.norm.sf(w) + stats.norm.pdf(w) * (1 / u - 1 / w))


def burst_threshold_db(survey: Survey, false_per_recording: float = 0.03) -> float:
    """The level that a cell of noise passes about false_per_recording times in the whole map.

    It is the level for transforms that do not overlap, so with those that do it is passed even less. A lower one
    would break a wide pulse into more pieces, and the scan finds the weaker signals.
    """
    averages = survey.averages / OVERLAPPED
    cells = max(1.0, survey.seconds / survey.burst_row_s * survey.burst_freqs.size)
    wanted = false_per_recording / cells
    ratio = float(optimize.brentq(lambda r: noise_tail(r, averages) - wanted, 1.5, 200))
    return 10.0 * float(np.log10(ratio)) + 0.5  # the map holds rounded half-dB steps


def merge_spans(spans: Sequence[Span], gap: float) -> list[Span]:
    out: list[Span] = []
    for span in sorted(spans, key=lambda s: s.start):
        if out and span.start - out[-1].stop <= gap:
            if span.stop > out[-1].stop:
                out[-1] = Span(out[-1].start, span.stop)
        else:
            out.append(span)
    return out


def _limit_spans(spans: list[Span]) -> tuple[Span, ...]:
    if len(spans) > MAX_SPANS:
        gaps = sorted(b.start - a.stop for a, b in itertools.pairwise(spans))
        spans = merge_spans(spans, gaps[len(spans) - MAX_SPANS])
    return tuple(spans)


def _runs(mask: NDArray[np.bool_], join: int = 1) -> list[tuple[int, int]]:
    """Start and stop of each run of True, joining runs less than join apart."""
    edges = np.flatnonzero(np.diff(np.concatenate([[0], mask.view(np.int8), [0]])))
    runs: list[tuple[int, int]] = []
    for start, stop in edges.reshape(-1, 2).tolist():
        if runs and start - runs[-1][1] < join:
            runs[-1] = (runs[-1][0], stop)
        else:
            runs.append((start, stop))
    return runs


def _split(level_db: NDArray[np.floating], start: int, stop: int) -> list[tuple[int, int]]:
    """Cut a wide run where its profile dips well below the peaks on both sides."""
    out: list[tuple[int, int]] = []
    pending = [(start, stop)]
    while pending:
        a, b = pending.pop()
        part = level_db[a:b]
        if part.size < 3:
            out.append((a, b))
            continue
        left = np.maximum.accumulate(part)
        right = np.maximum.accumulate(part[::-1])[::-1]
        depth = np.minimum(left, right) - part
        cut = int(np.argmax(depth))
        if depth[cut] < SPLIT_DB:
            out.append((a, b))
        else:
            pending += [(a, a + cut), (a + cut + 1, b)]
    return sorted(piece for piece in out if piece[1] > piece[0])


def _humps(
    level_db: NDArray[np.floating], pieces: list[tuple[int, int]], near: float
) -> list[tuple[int, int]]:
    """Put back together the two equal humps of one frequency-shift signal, which a strong one shows."""
    out: list[tuple[int, int]] = []
    tops = [a + int(np.argmax(level_db[a:b])) for a, b in pieces]
    for index, (start, stop) in enumerate(pieces):
        if (
            out
            and tops[index] - tops[index - 1] < near
            and abs(level_db[tops[index]] - level_db[tops[index - 1]]) < HUMPS_DB
        ):
            out[-1] = (out[-1][0], stop)
        else:
            out.append((start, stop))
    return out


def _edges(power: NDArray[np.floating], share: float = 0.005) -> tuple[int, int]:
    """First and last index that hold all but a small share of the power at each end."""
    total = np.cumsum(np.maximum(power, 0))
    if total.size == 0 or total[-1] <= 0:
        return 0, power.size
    low = int(np.searchsorted(total, total[-1] * share))
    high = int(np.searchsorted(total, total[-1] * (1 - share))) + 1
    return low, min(high, power.size)


def band_power(survey: Survey, low_hz: float, high_hz: float) -> NDArray[np.float32]:
    """Power over the floor in a band, for each row of the burst map. Noise alone gives 1."""
    assert survey.bursts is not None
    width = GROUP * survey.bin_hz
    first = int(np.clip(np.floor((low_hz - survey.freqs[0]) / width), 0, survey.burst_freqs.size))
    last = int(
        np.clip(np.ceil((high_hz - survey.freqs[0]) / width), first + 1, survey.burst_freqs.size)
    )
    first = min(first, survey.burst_freqs.size - 1)
    out = np.zeros(survey.bursts.shape[0], np.float32)
    table = HALF_DB.astype(np.float32)
    for column in range(first, last):
        out += table[survey.bursts[:, column]]
    return out / max(1, last - first)


def times_on_air(survey: Survey, low_hz: float, high_hz: float) -> tuple[tuple[Span, ...], float]:
    """When a band is on air, and for what share of the recording."""
    power = band_power(survey, low_hz, high_hz)
    columns = max(1.0, (high_hz - low_hz) / (GROUP * survey.bin_hz))
    noise = 1.0 / np.sqrt(survey.averages * _INDEPENDENT * columns)
    top = float(np.percentile(power, 95)) - 1.0
    strongest = float(np.percentile(power, 99.9)) - 1.0
    # on air for less than 5% of the time, but clear when it is
    rare = strongest > max(10 * noise, 10 * top)
    if 0 < top < 10 * noise and not rare:
        # weak but perhaps steady: look over a longer time, so that noise does not chop it up
        smooth = min(power.size // 8, max(1, round((10 * noise / max(top, 0.5 * noise)) ** 2)))
        steady = ndimage.uniform_filter1d(power, max(1, smooth), mode="nearest")
        noise = noise / np.sqrt(max(1, smooth))
        power = steady
        top = float(np.percentile(power, 95)) - 1.0
        strongest = float(np.percentile(power, 99.9)) - 1.0
    level = top if top > 4 * noise and not rare else strongest
    on = power > 1.0 + max(4 * noise, 0.2 * level)
    if rare:
        # a burst only partly fills its first and last rows, and its start and end are what a decoder needs
        on = ndimage.binary_dilation(on) & (power > 1.0 + 4 * noise)
    if not on.any():
        smooth = ndimage.uniform_filter1d(power, 25)
        on = smooth > 1.0 + max(noise, 0.5 * (float(smooth.max()) - 1.0))
    step = survey.burst_row_s
    runs = _runs(on, join=3)
    spans = [Span(a * step, b * step) for a, b in runs]
    duty = sum(s.seconds for s in spans) / survey.seconds
    return _limit_spans(spans), min(1.0, duty)


def _steady(survey: Survey, moments: list[_Patch]) -> list[Candidate]:
    usable = survey.usable
    floor = survey.floor_db
    waterfall = survey.waterfall_db.astype(np.float32)
    mean_db = survey.mean_db
    # a pulse across the whole slice lifts every bin of its row, which would look like many signals
    quiet = np.ones(waterfall.shape[0], bool)
    for patch in moments:
        row = survey.burst_row_s / survey.row_s
        quiet[int(patch.start * row) : int(patch.stop * row) + 1] = False
    if not quiet.all() and quiet.sum() >= max(5, 0.2 * quiet.size):
        waterfall = waterfall[quiet]
        mean_db = 10 * np.log10(np.mean(10 ** (waterfall / 10), axis=0))
    strongest = max(3, round(0.01 * waterfall.shape[0]))
    if waterfall.shape[0] > strongest:
        top = np.partition(waterfall, -strongest, axis=0)[-strongest:]
    else:
        top = waterfall
    peak = 10 * np.log10(np.mean(10 ** (top / 10), axis=0))
    mean_over = mean_db - floor
    peak_over = peak - floor
    hits = (mean_over > STEADY_DB) | (peak_over > PEAK_DB)
    # a line much narrower than a bin barely lifts it, but over a whole recording the mean is very smooth
    line = mean_over - ndimage.median_filter(mean_over, 15, mode="nearest")
    hits |= line > max(
        LINE_DB, 10 * 4.34 / np.sqrt(waterfall.shape[0] * survey.row_s * survey.bin_hz)
    )
    hits[: usable.start] = False
    hits[usable.stop :] = False
    profile = np.maximum(mean_over, peak_over)
    out: list[Candidate] = []
    split_bins = SPLIT_HZ / survey.bin_hz
    for start, stop in _runs(hits, JOIN_BINS):
        pieces = [(start, stop)]
        if stop - start > split_bins:
            smooth = ndimage.uniform_filter1d(profile, 3)
            pieces = _humps(smooth, _split(smooth, start, stop), TONES_HZ / survey.bin_hz)
        for a, b in pieces:
            # judge the edges on whichever of the mean and the strongest rows shows the signal better
            use_peak = peak_over[a:b].max() > mean_over[a:b].max() + 3.0
            over = 10 ** ((peak_over if use_peak else mean_over)[a:b] / 10) - 1.0
            low, high = _edges(over)
            out.append(_candidate(survey, a + low, a + high, over[low:high], peak))
    return out


def _candidate(
    survey: Survey,
    low: int,
    high: int,
    over: NDArray[np.floating],
    peak: NDArray[np.floating],
) -> Candidate:
    half = survey.bin_hz / 2
    low_hz, high_hz = survey.freqs[low] - half, survey.freqs[high - 1] + half
    spans, duty = times_on_air(survey, low_hz, high_hz)
    weights = np.maximum(over, 0)
    if weights.sum() > 0 and high - low <= 5:
        centre = float(np.average(survey.freqs[low:high], weights=weights))
    else:
        centre = (low_hz + high_hz) / 2
    ratio = max(float(weights.mean()), 1e-3)
    if duty and duty < 0.9:  # the profile is an average over silence as well
        rows = max(3, round(0.01 * survey.waterfall_db.shape[0]))
        covered = min(1.0, duty * survey.seconds / (rows * survey.row_s))
        ratio = ratio / max(covered, 0.02) if covered < 1 else ratio
    return Candidate(
        id=-1,
        low_hz=round(low_hz),
        high_hz=round(high_hz),
        centre_hz=round(centre),
        snr_db=10 * float(np.log10(ratio)),
        peak_db=float(peak[low:high].max()),
        duty=duty,
        spans=spans,
        origin="steady",
    )


def _usable_columns(survey: Survey) -> NDArray[np.bool_]:
    columns = np.zeros(survey.burst_freqs.size, bool)
    columns[survey.usable.start // GROUP + 1 : survey.usable.stop // GROUP - 1] = True
    return columns


def _broadband(survey: Survey) -> list[_Patch]:
    """Moments when a large part of the slice rises at once. Taken cell by cell they fall to pieces."""
    assert survey.bursts is not None
    where = np.flatnonzero(_usable_columns(survey))
    if where.size < 40:
        return []
    out = []
    raised = survey.bursts[:, where[0] : where[-1] + 1] > round(GROW_DB * 2) + UNDER
    share = raised.mean(axis=1)
    if np.median(share) > 0.2:  # a slice that is always this full has no pulses to tell apart
        return []
    level = 0.35
    if len(_runs(share > level)) >= 3:  # with pulses about, look for their weaker ones as well
        spread = 1.4826 * float(np.median(np.abs(share - np.median(share))))
        level = min(level, max(0.05, float(np.median(share)) + 8 * spread))
    # a pulse lifts the whole slice; a wide signal, however short, leaves some part of it quiet
    quarters = np.array([part.mean(axis=1) for part in np.array_split(raised, 4, axis=1)])
    for start, stop in _runs((share > level) & (quarters.min(axis=0) > 0.4 * level)):
        part = HALF_DB[survey.bursts[start:stop][:, where]].mean(axis=0) - 1.0
        out.append(_Patch(int(where[0]), int(where[-1]) + 1, start, stop, float(part.mean())))
    return out


def _cores(cells: NDArray[np.uint8], moment: _Patch) -> list[_Patch]:
    """The narrow signals that lifted the whole slice for a moment, or the moment itself if none did.

    A very strong transmitter close by raises everything else through the receiver's own limits.
    """
    level = HALF_DB[cells[moment.start : moment.stop, moment.low : moment.high]].mean(axis=0)
    around, top = float(np.median(level)), float(level.max())
    if top < 10 ** (CORE_DB / 10) * around:
        return [moment]
    out = []
    for start, stop in _runs(level > max(10 * around, top / 100), 3):
        low, high = _edges(level[start:stop], 0.02)
        power = float(level[start + low : start + high].mean()) - 1.0
        first = moment.low + start
        out.append(_Patch(first + low, first + high, moment.start, moment.stop, power))
    return out


def _patches(survey: Survey, skip: NDArray[np.bool_], moments: list[_Patch]) -> list[_Patch]:
    """Connected areas of the burst map that hold at least one cell noise would not reach."""
    assert survey.bursts is not None
    cells = survey.bursts
    hit = round(burst_threshold_db(survey) * 2) + UNDER
    grow = round(GROW_DB * 2) + UNDER
    mask = (cells > grow) & _usable_columns(survey) & ~skip
    out = []
    for patch in moments:
        mask[patch.start : patch.stop] = False
        out += _cores(cells, patch)
    labels, count = ndimage.label(mask, np.ones((3, 3), int))
    strong = np.unique(labels[(cells >= hit) & mask])
    strong = strong[strong > 0]
    if not strong.size:
        return out
    keep = np.zeros(count + 1, bool)
    keep[strong] = True
    where = np.flatnonzero(keep[labels].ravel())
    label = labels.ravel()[where]
    order = np.argsort(label, kind="stable")
    where, label = where[order], label[order]
    rows, cols = np.divmod(where, cells.shape[1])
    power = HALF_DB[cells.ravel()[where]] - 1.0
    first = np.flatnonzero(np.concatenate([[True], label[1:] != label[:-1]]))
    for begin, end in zip(first, np.append(first[1:], label.size), strict=True):
        c, p = cols[begin:end], power[begin:end]
        profile = np.bincount(c - c.min(), weights=p)
        low, high = _edges(profile, 0.02)
        out.append(
            _Patch(
                low=int(c.min()) + low,
                high=int(c.min()) + high,
                start=int(rows[begin:end].min()),
                stop=int(rows[begin:end].max()) + 1,
                power=float(profile[low:high].sum())
                / ((high - low) * (int(rows[begin:end].max()) + 1 - int(rows[begin:end].min()))),
            )
        )
    return out


def _freedom(transforms: float, bins: int) -> float:
    """How many independent values the mean over a box holds."""
    alike = bins + 2 * (bins - 1) * _ALIKE[1] ** 2 + 2 * max(0, bins - 2) * _ALIKE[2] ** 2
    return transforms * bins**2 / alike


def burst_limit_db(survey: Survey, seconds: float, width_hz: float) -> float:
    """How far over the noise in its own width one burst must be for the scan to see it, if a box fits it well."""
    rows = max(n for n in SCAN_ROWS if n == 1 or n * survey.burst_row_s <= seconds)
    cells = max(n for n in SCAN_CELLS if n == 1 or n * GROUP * survey.bin_hz <= width_hz)
    values = _freedom(survey.averages * rows, cells * GROUP)
    return 10 * float(
        np.log10(special.gammainccinv(values, stats.norm.sf(SCAN_SIGMA)) / values - 1)
    )


def _boxes(
    power: NDArray[np.float32],
    raised_bar: NDArray[np.bool_],
    heights: Sequence[int],
    widths: Sequence[int],
    around: int,
    freedom: Callable[[int, int], float],
) -> NDArray[np.float64]:
    """Boxes of power (rows by columns, noise 1) that stand out of their surroundings at the same moment.

    Comparing within one moment cancels changes of gain. Each line holds: score (1 at the limit), first and last row,
    first and last column, and power over the floor.
    """
    size = power.shape[1]
    beside = np.concatenate([[0], np.cumsum(raised_bar)])
    left = np.clip(np.arange(size) - around // 2, 0, size - around)
    found = [np.empty((0, 6))]
    level, height = power, 1  # means over half a box, except for the lowest box
    for tall in heights:
        if tall > power.shape[0]:
            break
        half = max(1, tall // 2)
        if half > height:
            count = level.shape[0] // 2
            level = 0.5 * (level[: 2 * count : 2] + level[1 : 2 * count : 2])
            height = half
        means = level if tall == 1 else 0.5 * (level[1:] + level[:-1])
        total = np.zeros((means.shape[0], size + 1), np.float32)
        np.cumsum(means, axis=1, out=total[:, 1:])
        near = (total[:, left + around] - total[:, left]) / np.float32(around)
        for wide in widths:
            if tall * wide < SCAN_LEAST or wide > around // 3:
                continue
            step = max(1, wide // 4)
            first = np.arange(0, size - wide + 1, step)
            values = freedom(tall, wide)
            limit = float(special.gammainccinv(values, stats.norm.sf(SCAN_SIGMA))) / values - 1.0
            bar = np.where(beside[first + wide] > beside[first], BESIDE, 1.0) * limit
            box = total[:, wide::step] - total[:, : size - wide + 1 : step]
            level_near = near[:, wide // 2 : wide // 2 + first[-1] + 1 : step]
            row, column = np.nonzero(box > level_near * (wide * (1.0 + bar)).astype(np.float32))
            if not row.size:
                continue
            excess = box[row, column] / (wide * level_near[row, column]) - 1.0
            score = excess / bar[column]
            if score.size > SCAN_KEPT:
                best = np.argpartition(score, -SCAN_KEPT)[-SCAN_KEPT:]
                row, column, excess, score = row[best], column[best], excess[best], score[best]
            start = row * half
            low = first[column]
            found.append(np.stack([score, start, start + tall, low, low + wide, excess], axis=1))
    return np.concatenate(found)


def _scan(survey: Survey, steady: Sequence[Candidate], known: Sequence[_Patch]) -> list[_Patch]:
    """Weak bursts: the mean over many lengths and widths shows what no single cell of a map does.

    The burst map gives the lengths up to 0.1 s and the waterfall the longer ones. Both are compared with the median of
    the recording first, so a signal that is on air for half of it or more is left to the steady search.
    """
    assert survey.bursts is not None
    usable = survey.usable
    first, last = usable.start // GROUP + 1, usable.stop // GROUP - 1  # columns
    around = min(last - first, round(AROUND_HZ / (GROUP * survey.bin_hz)))
    if around < 3:
        return []
    step = round(survey.row_s / survey.burst_row_s)
    bins = slice(first * GROUP, last * GROUP)
    fine = np.exp(survey.waterfall_db[:, bins].astype(np.float32) * np.float32(np.log(10) / 10))
    rows = fine.shape[0]
    median = np.median(fine, axis=0)
    # what is already found is set to the noise level, and boxes that touch it are dropped
    lines = np.zeros(median.size, bool)
    taken: list[_Area] = [(p.start, p.stop, p.low - first, p.high - first) for p in known]
    for c in steady:
        low = (c.low_hz - survey.freqs[0]) / survey.bin_hz / GROUP - first
        high = low + c.width_hz / survey.bin_hz / GROUP
        if c.duty > 0.5:
            lines[max(0, int(low * GROUP) - 8) : max(0, int(high * GROUP) + 9)] = True
        if c.duty > 0.5 or high - low < around / 2:  # more bursts of a known signal are no news
            taken.append((0, rows * step, low, high))
        else:
            taken += [
                (s.start / survey.burst_row_s, s.stop / survey.burst_row_s, low, high)
                for s in c.spans
            ]
    # a line is there in the quieter rows as well; a burst that lasts a third of the recording is not
    level = np.partition(fine, rows // 5, axis=0)[rows // 5]
    level = 10 * np.log10(ndimage.uniform_filter1d(level, 3, mode="nearest"))
    out = level - ndimage.median_filter(level, 41, mode="nearest")
    transforms = survey.row_s * survey.bin_hz  # in one row of the waterfall
    noise = 4.34 * 1.43 / np.sqrt(3 * transforms * rows)
    lines |= ndimage.binary_dilation(out > max(BESIDE_DB, 5 * noise), iterations=6)

    def blank(power: NDArray[np.float32], start: int, tall: int, wide: int) -> None:
        """Set what is known to 1, in a map whose first row is start and whose cells are tall and wide."""
        for a, b, low, high in taken:
            top, bottom = int(a // tall) - 1 - start, int(-(-b // tall)) + 1 - start
            if bottom > 0 and top < power.shape[0]:
                left, right = int(low * wide) - wide, int(high * wide) + 1 + wide
                power[max(0, top) : bottom, max(0, left) : max(0, right)] = 1.0

    def freedom(count: float, wide: int) -> float:
        # the median that everything is divided by is itself only an estimate
        return _freedom(count, wide) / (1 + 1.57 * count / (transforms * rows))

    fine /= median
    np.minimum(fine, SCAN_CLIP, out=fine)
    blank(fine, 0, step, GROUP)
    slow = _boxes(
        fine,
        lines,
        [n for n in SCAN_ROWS if n <= rows // 3],
        SCAN_BINS,
        around * GROUP,
        lambda tall, wide: freedom(tall * transforms, wide),
    )
    slow[:, 1:3] *= step
    slow[:, 3:5] /= GROUP
    found = [slow]
    floor = 10 ** ((survey.burst_offset()[first:last] / 2.0 + LOWEST_DB) / 10)
    quiet = (median.reshape(-1, GROUP).mean(axis=1) / floor).astype(np.float32)
    table = STEP_POWER.astype(np.float32)
    beside = lines.reshape(-1, GROUP).any(axis=1)
    longest = SCAN_ROWS[-1]
    for start in range(0, survey.bursts.shape[0], SCAN_CHUNK - longest):
        power = table[survey.bursts[start : start + SCAN_CHUNK, first:last]] / quiet
        np.minimum(power, SCAN_CLIP, out=power)
        blank(power, start, 1, 1)
        part = _boxes(
            power,
            beside,
            SCAN_ROWS,
            SCAN_CELLS,
            around,
            lambda tall, wide: freedom(tall * survey.averages, GROUP * wide),
        )
        part[:, 1:3] += start
        found.append(part)
    loud: list[_Patch] = []
    for c in steady:
        if c.duty > 0.9:
            continue  # its skirts are in the median
        # one that is on for a third of the time also shifts the median, which shows when it is off
        spans = c.spans if c.duty < 0.3 else (Span(0.0, survey.seconds),)
        low, high = ((hz - survey.freqs[0]) / survey.bin_hz / GROUP for hz in (c.low_hz, c.high_hz))
        power = 10 ** (c.snr_db / 10)
        loud += [
            _Patch(
                int(low),
                int(high) + 1,
                int(s.start / survey.burst_row_s),
                int(s.stop / survey.burst_row_s) + 1,
                power,
            )
            for s in spans
        ]
    return _no_skirts(_best(np.concatenate(found), taken, first), [*known, *loud], around)


def _best(boxes: NDArray[np.float64], taken: Sequence[_Area], first: int) -> list[_Patch]:
    """The best box of each group that touch each other, away from everything already taken."""
    out: list[_Patch] = []
    boxes = boxes[np.argsort(-boxes[:, 0], kind="stable")]
    for a, b, low, high in taken:
        if not len(boxes):
            return out
        boxes = boxes[~_touches(boxes, a, b, low, high)]
    while len(boxes) and len(out) < MAX_SPANS:
        _, a, b, low, high, excess = boxes[0].tolist()
        left, right = first + int(low), first + int(-(-high // 1))
        out.append(_Patch(left, right, int(a), int(b), excess, weak=True))
        boxes = boxes[~_touches(boxes, a, b, low, high)]
    return out


def _no_skirts(found: Sequence[_Patch], loud: Sequence[_Patch], around: int) -> list[_Patch]:
    """Leave out what a much stronger signal close by lifts while it is on air."""
    others = np.array([(p.start, p.stop, p.low, p.high, p.power) for p in loud]).reshape(-1, 5)
    start, stop, low, high, power = others.T
    reach = np.clip(3 * (high - low), around / 2, around)
    return [
        p
        for p in found
        if not np.any(
            (power > SKIRT * p.power)
            & (start < p.stop)
            & (stop > p.start)
            & (np.maximum(low - p.high, p.low - high) < reach)
        )
    ]


def _touches(
    boxes: NDArray[np.float64], start: float, stop: float, low: float, high: float
) -> NDArray[np.bool_]:
    """Boxes that share time with an area and are within half its width of it, or a cell."""
    reach = max(1.0, 0.5 * (high - low))
    return (
        (boxes[:, 1] < stop + 1)
        & (boxes[:, 2] > start - 1)
        & (boxes[:, 3] < high + reach)
        & (boxes[:, 4] > low - reach)
    )


def _bursts(survey: Survey, steady: list[Candidate], moments: list[_Patch]) -> list[Candidate]:
    group_hz = GROUP * survey.bin_hz
    skip = np.zeros(survey.burst_freqs.size, bool)
    for c in steady:
        if c.duty > 0.5:
            a = int((c.low_hz - survey.freqs[0]) // group_hz)
            b = int((c.high_hz - survey.freqs[0]) // group_hz) + 1
            skip[max(0, a) : b] = True
    clusters: list[list[_Patch]] = []
    patches = _patches(survey, skip, moments)
    patches += _scan(survey, steady, patches + moments)
    for patch in sorted(patches, key=lambda p: p.low + p.high):
        middle, width = (patch.low + patch.high) / 2, patch.high - patch.low
        for cluster in reversed(clusters[-40:]):
            other = cluster[0]
            their_middle, their_width = (other.low + other.high) / 2, other.high - other.low
            near = max(0.25 * min(width, their_width), 5000 / group_hz)
            if (
                abs(middle - their_middle) <= near
                and max(width, their_width) <= 2.5 * min(width, their_width) + 1
            ):
                cluster.append(patch)
                break
        else:
            clusters.append([patch])
    out = []
    step = survey.burst_row_s
    first_hz = survey.freqs[0] - survey.bin_hz / 2
    for cluster in clusters:
        weights = np.array([p.power * (p.stop - p.start) for p in cluster])
        low = float(np.average([p.low for p in cluster], weights=weights))
        high = float(np.average([p.high for p in cluster], weights=weights))
        low_hz, high_hz = first_hz + low * group_hz, first_hz + high * group_hz
        spans = merge_spans([Span(p.start * step, p.stop * step) for p in cluster], 2.5 * step)
        out.append(
            Candidate(
                id=-1,
                low_hz=round(low_hz),
                high_hz=round(high_hz),
                centre_hz=round((low_hz + high_hz) / 2),
                snr_db=10
                * float(
                    np.log10(max(1e-3, np.average([p.power for p in cluster], weights=weights)))
                ),
                peak_db=float(
                    survey.max_db[survey.index(low_hz) : survey.index(high_hz) + 1].max()
                ),
                duty=min(1.0, sum(s.seconds for s in spans) / survey.seconds),
                spans=_limit_spans(spans),
                origin="scan" if all(p.weak for p in cluster) else "burst",
            )
        )
    return out


def _join(first: Candidate, second: Candidate) -> Candidate:
    low, high = min(first.low_hz, second.low_hz), max(first.high_hz, second.high_hz)
    stronger = first if first.snr_db >= second.snr_db else second
    spans = _limit_spans(merge_spans([*first.spans, *second.spans], 0.0))
    return replace(
        stronger,
        low_hz=low,
        high_hz=high,
        centre_hz=(low + high) // 2,
        spans=spans,
        duty=max(first.duty, second.duty),
    )


def _same_tones(a: Candidate, b: Candidate) -> bool:
    """Test neighbouring peaks before companion suppression can discard one."""
    gap = b.low_hz - a.high_hz
    if max(a.duty, b.duty) >= 0.9 or gap >= TONES_HZ:
        return False
    narrow, wide = sorted((a.width_hz, b.width_hz))
    if wide < 1.6 * narrow and abs(a.snr_db - b.snr_db) < 3:
        return shared_time(a.spans, b.spans) > 0.8
    # The valley can fall to one side, giving one tone most of the centre
    # bins. Allow that only for repeated, closely matched burst envelopes.
    return (
        0 <= gap <= 0.5 * narrow
        and wide <= 2.3 * narrow
        and abs(a.peak_db - b.peak_db) < 1.5
        and min(len(a.spans), len(b.spans)) >= 3
        and shared_time(a.spans, b.spans) > 0.88
    )


def _join_tones(found: list[Candidate]) -> list[Candidate]:
    """Two equal lines that switch on and off together are the two tones of one weak signal."""
    out: list[Candidate] = []
    for c in sorted(found, key=lambda c: c.centre_hz):
        last = out[-1] if out else None
        if last and _same_tones(last, c):
            out[-1] = _join(last, c)
        else:
            out.append(c)
    return out


def _splatter(burst: Candidate, steady: Sequence[Candidate]) -> bool:
    """A strong signal that peaks for a moment also spills over its own edges, about 25 dB down."""
    for other in steady:
        gap = max(burst.low_hz - other.high_hz, other.low_hz - burst.high_hz)
        edge = gap < EDGE_HZ and burst.width_hz < 0.5 * other.width_hz
        if edge and other.duty > 0.5 and burst.peak_db < other.peak_db - 3:
            return True  # a wide FM signal swings past its usual edge on loud passages
        if gap > max(1.5 * other.width_hz, CLICK_HZ) or burst.duty > 0.1:
            continue
        if gap < 1.5 * other.width_hz and burst.peak_db < other.peak_db - 14:
            return True
        if burst.peak_db < other.peak_db - 6 and _clicks(burst, other):
            return True
    return False


def _clicks(burst: Candidate, other: Candidate) -> bool:
    """Whether every burst is a click from the other signal switching on or off."""
    edges = np.array([[s.start, s.stop] for s in other.spans]).ravel()
    return all(
        s.seconds < CLICK_S and np.abs(edges - (s.start + s.stop) / 2).min() < CLICK_S
        for s in burst.spans
    )


def companions(found: Sequence[Candidate], row_s: float) -> set[int]:
    """Ids of pieces of a stronger signal close by: they are only ever on air when it is."""
    out: set[int] = set()
    slack = 2 * row_s
    ordered = sorted(found, key=lambda c: -c.peak_db)
    for index, main in enumerate(ordered):
        if main.id in out or not main.spans:
            continue
        starts = np.array([s.start - slack for s in main.spans])
        stops = np.array([s.stop + slack for s in main.spans])
        on = min(1.0, main.duty * (1 + 2 * slack * len(starts) / max(main.on_air_s, 1e-6)))
        reach = max(1.5 * main.width_hz, COMPANION_HZ)
        for c in ordered[index + 1 :]:
            gap = max(c.low_hz - main.high_hz, main.low_hz - c.high_hz)
            if c.id in out or c.teeth or gap > reach or not c.spans:
                continue
            wider = gap <= TOUCH_HZ and c.width_hz > 2 * main.width_hz
            if wider and c.snr_db > main.snr_db - WHOLE_DB:
                continue  # the stronger one is a tone of this one, split off by the search
            middle = np.array([(s.start + s.stop) / 2 for s in c.spans])
            at = np.searchsorted(starts, middle, side="right") - 1
            shared = int(np.count_nonzero((at >= 0) & (middle <= stops[at])))
            # chance would put a burst inside the other's bursts with probability "on"
            chance = float(stats.binom.sf(shared - 1, middle.size, on))
            if shared >= 0.65 * middle.size and chance < (1e-2 if gap <= TOUCH_HZ else 1e-4):
                out.add(c.id)
    return out


def find(survey: Survey) -> list[Candidate]:
    """All candidates of a recording, in frequency order, with ids that are their positions."""
    moments = _broadband(survey)
    steady = _steady(survey, moments)
    found = list(steady)
    for burst in _bursts(survey, steady, moments):
        for index, other in enumerate(steady):
            overlap = min(burst.high_hz, other.high_hz) - max(burst.low_hz, other.low_hz)
            if overlap >= 0.5 * burst.width_hz:
                # the burst map is coarse: its edges are only good to a cell or two
                if burst.width_hz <= 1.5 * other.width_hz + 2 * GROUP * survey.bin_hz:
                    spans = _limit_spans(merge_spans([*other.spans, *burst.spans], 0.0))
                    duty = min(1.0, sum(s.seconds for s in spans) / survey.seconds)
                    steady[index] = found[index] = replace(other, spans=spans, duty=duty)
                    break
                if shared_time(burst.spans, other.spans) > 0.6:  # one signal, seen narrow and wide
                    wider = _join(other, burst)
                    steady[index] = found[index] = wider
                    break
                if burst.snr_db > other.snr_db - 3:
                    continue
        else:
            if not _splatter(burst, steady):
                found.append(burst)
    found = _join_tones(found)
    found.sort(key=lambda c: c.snr_db, reverse=True)
    found = sorted(found[:MAX_CANDIDATES], key=lambda c: c.centre_hz)
    return [replace(c, id=index) for index, c in enumerate(found)]
