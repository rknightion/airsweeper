"""Finds a clock in the times of bursts, and adds up a recording on it.

Every test here ends in a chance: how often scattered bursts would look this regular somewhere in one recording. The
result counts when that is below FALSE. The chances are worked out, and checked against scattered times in the tests.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage, stats

from airsweeper.candidates import STEP_POWER
from airsweeper.survey import GROUP, UNDER, Survey

FALSE = 0.01  # of recordings with nothing regular in them
type Floats = NDArray[np.float64]

# repeated bursts
HEIGHTS = (2, 4, 8, 16, 32)  # rows of the burst map, 2 ms each, over which power is averaged
WIDTHS = (1, 2, 4, 8)  # its columns, about 5 kHz each
SHORTEST_S = 0.1
REPEATING_S = 0.25  # shorter trains can support a hopper, but cannot name a signal on their own
LEAST = 5  # bursts
PICKED = 0.015  # the strongest share of the moments of each column
AROUND_HZ = 490_000
CLIP = 100.0
CHUNK = 2_000_000  # pairs at a time
COLUMNS = 256  # at a time


@dataclass(frozen=True, slots=True)
class Train:
    """Bursts at one place at a fixed interval."""

    low: int  # columns of the burst map
    high: int
    interval_s: float
    burst_s: float  # length of the box that showed it best, not of the burst
    times: tuple[float, ...]  # middle of each burst that was found
    expected: int  # how many there would be if none was missing
    snr_db: float
    chance: float  # log10


def _boxes(total: NDArray[np.float32], tall: int) -> NDArray[np.float32]:
    """Means over tall rows, every half of tall, from means over half of that."""
    return 0.5 * (total[1:] + total[:-1]) if tall > 1 else total


def _follow(
    hit: NDArray[np.int8], column: NDArray, first: Floats, interval: Floats, steps: int, way: int
) -> tuple[NDArray[np.int64], Floats, Floats]:
    """Walk along each train from burst to burst, correcting its interval.

    Gives the number of bursts met, the time of the last one and the number of intervals to it.
    """
    met = np.zeros(column.size, np.int64)
    last, count = first.copy(), np.zeros(column.size)
    size = hit.shape[1]
    for k in range(1, steps + 1):
        expected = last + way * (k - count) * interval
        place = np.rint(expected).astype(np.int64)
        inside = (place >= 0) & (place < size)
        offset = np.where(inside, hit[column, np.clip(place, 0, size - 1)], 9)
        good = offset != 9
        if not inside.any():
            break
        met += good
        last = np.where(good, place + offset, last)
        count = np.where(good, k, count)
        # a first estimate from two bursts is only good to a row, one from many much better
        interval = np.where(good & (k > 1), np.abs(last - first) / np.maximum(count, 1), interval)
    return met, last, count


def _search(means: NDArray[np.float32], row_s: float, trials: int) -> list[tuple]:
    """Trains in a map whose rows are half a box apart: (chance, column, interval, rows of the bursts, expected)."""
    rows, columns = means.shape
    keep = int(np.clip(PICKED * rows, 12, 200))
    top = means == ndimage.maximum_filter1d(means, 5, axis=0, mode="nearest")
    ranked = np.where(top, means, 0.0)
    picked = np.argpartition(ranked, -keep, axis=0)[-keep:]
    picked = np.sort(picked, axis=0).T  # columns by events
    nearest = np.full((columns, rows), 9, np.int8)
    index = np.arange(columns)[:, None]
    for offset in (-1, 1, 0):  # the event itself is written last
        place = picked + offset
        good = (place >= 0) & (place < rows)
        nearest[(index * np.ones_like(picked))[good], place[good]] = -offset
    chance = (nearest != 9).mean(axis=1)
    shortest, longest = SHORTEST_S / row_s, rows / (LEAST - 1)
    pairs = np.array(list(itertools.combinations(range(keep), 2)))
    out: list[tuple] = []
    block = max(1, CHUNK // len(pairs))
    for start in range(0, columns, block):
        part = picked[start : start + block]
        gap = part[:, pairs[:, 1]] - part[:, pairs[:, 0]]
        c, p = np.nonzero((gap >= shortest) & (gap <= longest))
        first = part[c, pairs[p, 0]].astype(float)
        interval = gap[c, p].astype(float)
        c = c + start
        # two more bursts must follow at once, which few chance pairs manage
        met, last, count = _follow(nearest, c, first + interval, interval, 2, 1)
        good = met == 2
        c, first = c[good], first[good]
        interval = (last[good] - first) / (count[good] + 1)
        if not c.size:
            continue
        steps = int(rows / shortest) + 1
        ahead, end, up = _follow(nearest, c, first, interval, steps, 1)
        better = np.where(up > 0, (end - first) / np.maximum(up, 1), interval)
        behind, begin, down = _follow(nearest, c, first, better, steps, -1)
        hits = ahead + behind + 1
        better = (end - begin) / np.maximum(up + down, 1)
        places = np.maximum(hits, np.floor((rows - 1) / better).astype(int))
        # the first two bursts set the clock, so they prove nothing
        logs = stats.binom.logsf(hits - 3, places - 2, chance[c]) / np.log(10)
        # Count every possible pair in every box, not just the pairs whose gaps pass the period cut.
        logs = logs + np.log10(len(pairs) * trials)
        # Closely spaced visits compete for the fixed pool of peaks. A short train can be sparse,
        # but will only be used if several channels and their slots corroborate it.
        coverage = np.where(better * row_s < REPEATING_S, 0.25, 0.5)
        for i in np.flatnonzero(
            (logs < np.log10(FALSE)) & (hits >= LEAST) & (hits >= coverage * places)
        ):
            out.append(
                (float(logs[i]), int(c[i]), float(better[i]), float(first[i]), int(places[i]))
            )
    return _clean(out, nearest, rows)


def _clean(found: list[tuple], nearest: NDArray[np.int8], rows: int) -> list[tuple]:
    """The best train of each column, without those that are only part of something faster or bunched."""
    best: dict[int, tuple] = {}
    for item in sorted(found):
        best.setdefault(item[1], item)
    out = []
    for logs, column, interval, first, places in best.values():
        numbers = np.arange(np.ceil(-first / interval), (rows - 1 - first) / interval + 1e-9)
        times = first + numbers * interval

        def met(shift: float, times: Floats = times, column: int = column) -> NDArray[np.bool_]:
            place = np.rint(times + shift).astype(int)
            good = (place >= 0) & (place < rows)
            return good & (nearest[column, np.clip(place, 0, rows - 1)] != 9)

        on = met(0.0)
        count = int(on.sum())
        faster = any(
            min(met(j * interval / k).sum() for j in range(1, k)) > 0.6 * count
            for k in (2, 3, 5, 7)
        )
        # bursts that come in bunches fill other phases of the interval nearly as well
        others = [int(met(s).sum()) for s in np.arange(4.0, interval - 4.0, 1.0)]
        if faster or count < LEAST or count < 1.5 * max(others, default=0) + 1:
            continue
        place = np.rint(times[on]).astype(int)
        out.append((logs, column, interval, place + nearest[column, place], places))
    return out


def _even(survey: Survey, low: int, high: int, usable: tuple[int, int]) -> NDArray[np.float32]:
    """Power of the burst map over its surroundings at the same moment, so that changes of gain cancel out."""
    assert survey.bursts is not None
    table = STEP_POWER.astype(np.float32)
    around = max(3, min(usable[1] - usable[0], round(AROUND_HZ / (GROUP * survey.bin_hz))))
    first, last = max(usable[0], low - around), min(usable[1], high + around)
    power = np.minimum(table[survey.bursts[:, first:last]], np.float32(CLIP))
    # a strong signal must not push down everything around it
    level = ndimage.uniform_filter1d(np.minimum(power, 3.0), around, axis=1, mode="nearest")
    return (power / level)[:, low - first : high - first]


def trains(survey: Survey, low: int, high: int) -> list[Train]:
    """All trains between two columns of the burst map, the clearest first."""
    # Count the boxes actually tried at each height, including the overlap between parts.
    parts = [
        (start, min(high, start + COLUMNS + WIDTHS[-1])) for start in range(low, high, COLUMNS)
    ]
    trials = len(HEIGHTS) * sum(
        (end - start - wide) // max(1, wide // 2) + 1
        for start, end in parts
        for wide in WIDTHS
        if end - start >= wide
    )
    found: list[Train] = []
    for start, end in parts:
        found += _part(survey, start, end, (low, high), trials)
    out: list[Train] = []
    for train in sorted(found, key=lambda t: t.chance):
        if not any(_same(train, other) for other in out):
            out.append(train)
    return out


def _part(survey: Survey, low: int, high: int, usable: tuple[int, int], trials: int) -> list[Train]:
    """Bursts that repeat at a fixed interval, each perhaps far too weak to be seen alone.

    In every column of the burst map the strongest moments are taken, whatever their level. In noise they are scattered
    evenly, so the chance that many of them fall on one clock is known.
    """
    level = _even(survey, low, high, usable)
    found: list[Train] = []
    height = 1
    for tall in HEIGHTS:
        while height < tall // 2:
            count = level.shape[0] // 2
            level = 0.5 * (level[: 2 * count : 2] + level[1 : 2 * count : 2])
            height *= 2
        means = _boxes(level, tall)
        row_s = height * survey.burst_row_s
        if means.shape[0] < 40:
            break
        total = np.zeros((means.shape[0], means.shape[1] + 1), np.float32)
        np.cumsum(means, axis=1, out=total[:, 1:])
        for wide in WIDTHS:
            if wide > means.shape[1]:
                break
            step = max(1, wide // 2)
            box = (total[:, wide::step] - total[:, : means.shape[1] - wide + 1 : step]) / wide
            for logs, c, interval, places, expected in _search(box, row_s, trials):
                first = low + c * step
                times = tuple(((places + 1) * row_s).tolist())
                power = float(box[places, c].mean()) - 1.0
                train = Train(
                    first,
                    first + wide,
                    interval * row_s,
                    tall * survey.burst_row_s,
                    times,
                    expected,
                    10 * float(np.log10(max(power, 1e-3))),
                    logs,
                )
                found.append(train)
    return found


def _same(train: Train, other: Train) -> bool:
    if train.low > other.high + 8 or other.low > train.high + 8:
        return False
    near = np.abs(np.subtract.outer(train.times, other.times)).min(axis=1)
    return bool(np.mean(near < max(0.03, train.burst_s, other.burst_s)) > 0.4)


# hopping

MOST = 4000  # bursts that are compared with each other


@dataclass(frozen=True, slots=True)
class Channel:
    column: float  # of the burst map
    phase_s: float  # start of its slot in the cycle
    width: int  # columns
    score: float


def cycle(
    starts: Sequence[float], places: Sequence[int], shortest_s: float, seconds: float, row_s: float
) -> tuple[float, float] | None:
    """The time after which bursts come back to the same channel, and its chance (log10).

    The chance is that of the same times with the channels dealt out at random, so a clock alone makes no cycle.
    """
    when, where = (
        np.array(starts)[-MOST:],
        np.unique(np.array(places)[-MOST:], return_inverse=True)[1],
    )
    width = 2 * row_s
    size = int(0.6 * seconds / width) + 2
    pairs = np.zeros(size)
    counts = np.zeros(size)
    lags = [np.empty(0)]
    for back in range(1, when.size):
        gaps = when[back:] - when[:-back]
        near_enough = (gaps >= shortest_s) & (gaps <= 0.6 * seconds)
        same = where[back:] == where[:-back]
        pairs += np.bincount((gaps[near_enough] / width).astype(int), minlength=size)
        lags.append(gaps[near_enough & same])
    lag = np.concatenate(lags)
    if not lag.size:
        return None
    counts = np.bincount((lag / width).astype(int), minlength=size).astype(float)
    near, total = (np.convolve(c, np.ones(3), mode="same") for c in (counts, pairs))
    level = total * float(np.sum((np.bincount(where) / where.size) ** 2))
    logs = stats.poisson.logsf(near - 1, level + 0.01) / np.log(10) + np.log10(size)
    top = int(np.argmin(logs))
    if logs[top] > np.log10(FALSE) or near[top] < LEAST:
        return None
    # multiples of the cycle stand out as well: take the shortest that does
    strong = np.flatnonzero((logs < np.log10(FALSE)) & (near >= 0.6 * near[top]))
    top = int(strong[0]) + int(np.argmax(near[strong[0] : strong[0] + 3]))
    for part in range(6, 1, -1):  # with few bursts a multiple may stand out alone, by luck
        about = slice(max(0, round(top / part) - 2), round(top / part) + 3)
        best = about.start + int(np.argmin(logs[about]))
        if logs[best] < np.log10(FALSE) and near[best] >= 0.4 * near[top]:
            top = best
            break
    rough = float(np.median(lag[np.abs(lag / width - top - 0.5) <= 1.5]))
    return refine(rough, 2 * width, when, where), float(logs[top])


def refine(rough_s: float, off_s: float, when: Floats, where: NDArray[np.integer]) -> float:
    """The cycle within off_s of a rough one that best lines up the visits to every channel."""
    span = max(float(np.ptp(when)), rough_s)
    trial = np.arange(rough_s - off_s, rough_s + off_s, 0.0002 * rough_s / span)
    best = np.zeros(trial.size)
    for channel in np.unique(where):
        mine = when[where == channel]
        if mine.size > 1:
            best += np.abs(np.exp(2j * np.pi * np.outer(1 / trial, mine)).sum(axis=1))
    return float(trial[np.argmax(best)])


def shared(trains: Sequence[Train], least: int, apart: float) -> tuple[float, list[Train]] | None:
    """The interval that the most trains on different channels have in common, and those trains."""
    most: list[Train] = []
    for one in trains:
        group: list[Train] = []
        for other in trains:
            alike = abs(other.interval_s / one.interval_s - 1) < 0.005
            if alike and all(abs(other.low - o.low) >= apart for o in group):
                group.append(other)
        if len(group) > len(most):
            most = group
    if len(most) < least:
        return None
    when = np.concatenate([t.times for t in most])
    where = np.repeat(np.arange(len(most)), [len(t.times) for t in most])
    rough = float(np.median([t.interval_s for t in most]))
    return refine(rough, 0.005 * rough, when, where), most


def clock(
    starts: Sequence[float], shortest_s: float, longest_s: float
) -> tuple[float, float] | None:
    """The step on which all the starts fall, and its chance (log10)."""
    when = np.unique(np.array(starts))
    span = float(np.ptp(when)) if when.size else 0.0
    if when.size < LEAST or span <= longest_s:
        return None
    rates = np.arange(1 / longest_s, 1 / shortest_s, 0.2 / span)
    power = np.concatenate(
        [
            np.abs(np.exp(2j * np.pi * np.outer(part, when)).sum(axis=1)) ** 2 / when.size
            for part in np.array_split(rates, max(1, rates.size * when.size // 4_000_000))
        ]
    )
    chance = -power.max() / np.log(10) + np.log10(max(1.0, 3 * span * (rates[-1] - rates[0])))
    if not rates.size or chance > np.log10(FALSE):
        return None
    # harmonics are as strong as the clock itself
    first = int(np.flatnonzero(power > 0.8 * power.max())[0])
    near = slice(max(0, first - 5), first + 6)
    return float(1 / rates[near][np.argmax(power[near])]), float(chance)


@dataclass(frozen=True, slots=True)
class Folded:
    """Every cycle of a recording added up, the even ones apart from the odd ones."""

    level: NDArray[np.float32]  # even or odd, moment in the cycle, column; in half dB
    cycle_s: float
    low: int  # the first column

    @property
    def step_s(self) -> float:
        return self.cycle_s / self.level.shape[1]


def fold(survey: Survey, cycle_s: float, low: int, high: int) -> Folded | None:
    """Add up every cycle of a recording, which shows channels that are too weak to see in one of them."""
    assert survey.bursts is not None
    rows = survey.bursts.shape[0]
    bins = max(4, round(cycle_s / survey.burst_row_s))
    turn, phase = np.divmod((np.arange(rows) + 0.5) * survey.burst_row_s / cycle_s, 1.0)
    half, where = turn.astype(int) % 2, (phase * bins).astype(int)
    level = np.zeros((2, bins, high - low), np.float32)
    counts = np.zeros((2, bins, 1), np.float32)
    for start in range(0, rows, 4096):
        part = slice(start, start + 4096)
        # one strong burst of something else must not decide
        over = np.minimum(survey.bursts[part, low:high], UNDER + 40).astype(np.float32)
        over -= np.median(over, axis=1, keepdims=True)
        np.add.at(level, (half[part], where[part]), over)
        np.add.at(counts, (half[part], where[part]), 1)
    if counts.min() < 1:
        return None
    level /= counts
    return Folded(level, cycle_s, low)


def burst_length(folded: Folded, channels: Sequence[Channel]) -> float:
    """How long the clearest channels are on air in each visit, at half their height."""
    bins = folded.level.shape[1]
    lengths = []
    for c in sorted(channels, key=lambda c: -c.score)[:9]:
        column = round(c.column) - folded.low
        near = slice(max(0, column - c.width // 2), column + c.width // 2 + 1)
        profile = folded.level[:, :, near].mean(axis=(0, 2))
        profile = ndimage.uniform_filter1d(profile - np.median(profile), 3, mode="wrap")
        first = round(c.phase_s / folded.step_s)
        turned = np.roll(profile, bins // 2 - first)
        peak = bins // 2 + int(np.argmax(turned[bins // 2 : bins // 2 + 5]))
        low = turned < 0.5 * turned[peak]
        before, after = np.flatnonzero(low[:peak]), np.flatnonzero(low[peak:])
        if before.size and after.size:
            lengths.append(peak + after[0] - before[-1] - 1)
    return float(np.median(lengths)) * folded.step_s if lengths else 0.0


def visits(folded: Folded, burst_s: float, width: int) -> list[Channel]:
    """The channels that show in a folded recording, each with its place in the cycle."""
    bins, columns = folded.level.shape[1:]
    low, step = folded.low, folded.step_s
    tall = max(1, round(0.8 * burst_s / step))
    scores = []
    for level in folded.level:
        mean = ndimage.uniform_filter1d(level, tall, axis=0, mode="wrap")
        mean = ndimage.uniform_filter1d(mean, width, axis=1, mode="nearest")
        middle = np.median(mean, axis=0)
        spread = 1.4826 * np.median(np.abs(mean - middle), axis=0) + 1e-3
        scores.append((mean - middle) / spread)
    both = (scores[0] + scores[1]) / np.sqrt(2)
    # a channel must show in the even and in the odd cycles
    both[np.minimum(scores[0], scores[1]) < 2.5] = 0
    limit = float(stats.norm.isf(FALSE / both.size)) + 1.0
    out: list[Channel] = []
    while len(out) < 1000:
        top = int(np.argmax(both))
        row, column = divmod(top, both.shape[1])
        if both[row, column] < limit:
            break
        reach = slice(max(0, column - width), column + width + 1)
        weights = np.maximum(both[row, reach] - 0.3 * both[row, column], 0)
        centre = float(np.average(np.arange(columns)[reach], weights=weights)) + low
        out.append(
            Channel(
                centre,
                ((row - (tall - 1) / 2) % bins) * step,
                width,
                float(both[row, column]),
            )
        )
        # one channel at a time, and each once in a cycle
        both[(np.arange(row - tall // 2, row + tall // 2 + 1)) % bins] = 0
        beside = slice(max(0, column - 4 * width), column + 4 * width + 1)
        both[(np.arange(row - tall + 1, row + tall)) % bins, beside] = 0
        flank = round(1.25 * tall)
        both[(np.arange(row - flank, row + flank + 1)) % bins, reach] = 0
        both[:, max(0, column - width // 2) : column + width // 2 + 1] = 0
    return out


def repeated_slots(
    folded: Folded, channels: Sequence[Channel], length: float, slots: int, least: int
) -> int:
    """The shortest block of slots that repeats on the same channels in both halves of the fold."""
    divisors = [n for n in range(least, slots // 2 + 1) if slots % n == 0]
    if not divisors:
        return slots
    bins, columns = folded.level.shape[1:]
    shifts = np.arange(slots) * bins / slots
    tall = max(1, round(0.5 * length / folded.step_s))
    heard = []
    for channel in channels:
        centre = round(channel.column) - folded.low
        half = channel.width // 2
        near = slice(max(0, centre - half), min(columns, centre + half + 1))
        profile = folded.level[:, :, near].mean(axis=2)
        profile = ndimage.uniform_filter1d(profile, tall, axis=1, mode="wrap")
        profile -= np.median(profile, axis=1, keepdims=True)
        middle = (channel.phase_s + length / 2) / folded.step_s - 0.5
        power = profile[:, np.rint(middle + shifts).astype(int) % bins]
        heard.append((power > 0.6 * np.maximum(power[:, :1], 0)).all(axis=0))
    return next((n for n in divisors if np.all(np.asarray(heard)[:, n::n])), slots)


def grid(values: Sequence[float], sizes: Floats) -> float | None:
    """The largest of sizes whose multiples, from some start, hold all the values. None if none does so clearly."""
    sizes = np.sort(sizes)
    line = np.exp(2j * np.pi * np.outer(1 / sizes, np.array(values)))
    fit = np.abs(line.mean(axis=1))
    best = float(fit.max())
    if best < 0.7 or len(values) * best**2 < np.log(sizes.size / FALSE):
        return None
    last = int(np.flatnonzero(fit > best - 0.05).max())  # smaller ones, such as a half, fit as well
    first = last
    while first and fit[first - 1] > best - 0.05:
        first -= 1
    return float(sizes[first + int(np.argmax(fit[first : last + 1]))])
