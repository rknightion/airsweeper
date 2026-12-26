"""Signals that show in when they are on air: frequency hoppers, and devices that repeat at a fixed interval.

No standard is behind this. Both tests compare what was heard with bursts at scattered times and give a name only when
such bursts would look as regular in fewer than one recording in a hundred; see folding.py.
"""

from __future__ import annotations

from collections.abc import Generator, Iterator, Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from airsweeper import folding
from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import Candidate, Certainty, Evidence, Fact, FactValue, Span, score_db
from airsweeper.survey import GROUP, Survey

NARROW_HZ = 600_000
QUIET = 0.3  # a candidate that is on air for more of the time is not made of bursts


@dataclass(frozen=True, slots=True)
class _Burst:
    start: float
    length: float
    candidate: Candidate
    channel: int


def _usual_length(c: Candidate) -> float:
    """The length of the bursts that make up most of the time on air."""
    lengths = np.sort([s.seconds for s in c.spans])
    total = np.cumsum(lengths)
    return float(lengths[np.searchsorted(total, total[-1] / 2)]) if lengths.size else 0.0


def _columns(survey: Survey) -> tuple[int, int]:
    return survey.usable.start // GROUP + 1, survey.usable.stop // GROUP - 1


def _score(chance: float) -> float:
    """0 where scattered bursts would do it once in a hundred recordings, 1 at a ten-thousand-millionth of that."""
    return score_db(-(chance - float(np.log10(folding.FALSE))))


class Timing:
    name = "timing"
    version = 2
    scope = "slice"
    types = ("hopping", "repeating")
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "hop": Fact("s", 0.001, 10),
        "cycle": Fact("s", 0.01, 1000),
        "slots": Fact("", 2, 10_000),
        "channels": Fact("", 2, 10_000),
        "spacing": Fact("Hz", 1000, 5e6),
        "order": Fact(numbers=True),
        "interval": Fact("s", folding.REPEATING_S, 1000),
        "heard": Fact("", folding.LEAST, 1e6),
        "expected": Fact("", folding.LEAST, 1e6),
    }
    CHANNELS = 5
    BURSTS = 12
    APART_HZ = 12_000  # pieces of one channel are closer together than this

    def wants(self, candidate: Candidate) -> bool:
        return not candidate.teeth

    def examine(self, subject: SliceSubject, context: Context) -> Iterator[Evidence]:
        survey, left = subject.survey, list(subject.candidates)
        low, high = _columns(survey)
        trains = folding.trains(survey, low, high) if high - low >= 8 else []
        while trains and (found := self._from_trains(survey, trains, left)):
            whole, evidence = found
            yield from evidence
            ours = {e.candidate.id for e in evidence if e.candidate}
            left = [c for c in left if c.id not in ours]
            trains = [t for t in trains if not self._visits(survey, t, whole, evidence[0].facts)]
        for evidence in self._hoppers(survey, left):
            yield evidence
            if (whole := evidence.candidate) and whole.teeth:
                trains = [t for t in trains if not self._visits(survey, t, whole, evidence.facts)]
        for train in trains:
            if train.interval_s < folding.REPEATING_S:
                continue
            if target := self._target(survey, train, subject.candidates):
                facts: dict[str, FactValue] = {
                    "interval": round(train.interval_s, 4),
                    "heard": len(train.times),
                    "expected": train.expected,
                }
                yield Evidence("repeating", Certainty.MEASURED, _score(train.chance), facts, target)

    def _from_trains(
        self, survey: Survey, trains: Sequence[folding.Train], candidates: Sequence[Candidate]
    ) -> tuple[Candidate, list[Evidence]] | None:
        """One hopping signal, from channels that are all visited at the same interval."""
        cell_hz = GROUP * survey.bin_hz
        found = folding.shared(trains, self.CHANNELS, self.APART_HZ / cell_hz)
        if found is None:
            return None
        cycle, group = found
        length = float(np.median([t.burst_s for t in group]))
        cycle, length, facts, channels = self._schedule(survey, cycle, length)
        if "slots" not in facts:
            return None  # several devices of one model share an interval too, but not the slots
        facts["cycle"] = round(cycle, 5)
        centres = [round(self._hz(survey, c.column)) for c in channels]
        facts["channels"] = len(centres)
        quiet = [c for c in candidates if c.width_hz < NARROW_HZ and c.duty < QUIET]
        members = self._members(survey, quiet, channels, facts, length)
        times = sorted(t for train in group for t in train.times)
        spans = [Span(max(0.0, t - length / 2), min(survey.seconds, t + length / 2)) for t in times]
        strong = max(group, key=lambda t: t.snr_db)
        whole = self._whole(
            survey,
            centres,
            max(c.width for c in channels) * cell_hz,
            max([strong.snr_db, *(c.snr_db for c in members)]),
            spans,
        )
        score = _score(min(t.chance for t in group))
        targets = (whole, *members)
        return whole, [Evidence("hopping", Certainty.MEASURED, score, facts, c) for c in targets]

    def _schedule(
        self, survey: Survey, cycle: float, length: float
    ) -> tuple[float, float, dict[str, FactValue], list[folding.Channel]]:
        """Measure the plan, folding again if the proposed cycle repeats its slots."""
        while (folded := folding.fold(survey, cycle, *_columns(survey))) is not None:
            channels, length = self._channels(folded, length)
            if len(channels) < self.CHANNELS:
                break
            facts, channels = self._plan(survey, channels, cycle, length)
            if "slots" not in facts or len(channels) < self.CHANNELS:
                break
            slots = int(facts["slots"])
            shortest = folding.repeated_slots(folded, channels, length, slots, self.CHANNELS)
            if shortest == slots:
                return cycle, length, facts, channels
            cycle *= shortest / slots
        return cycle, length, {}, []

    def _channels(
        self, folded: folding.Folded, length: float
    ) -> tuple[list[folding.Channel], float]:
        """The channels that are visited in every cycle, and how long a visit lasts."""

        def clearest(folded: folding.Folded, length: float) -> list[folding.Channel]:
            # weak or two-tone bursts are found in pieces, so the width is what shows them best together
            return max(
                (folding.visits(folded, length, width) for width in (1, 2, 4, 8, 16)),
                key=lambda found: sum(sorted(c.score for c in found)[-self.CHANNELS :]),
            )

        channels = clearest(folded, length)
        measured = folding.burst_length(folded, channels)
        if measured and not 0.8 < measured / length < 1.25:
            length = measured
            channels = clearest(folded, length)
        return channels, length

    def _whole(
        self,
        survey: Survey,
        centres: Sequence[int],
        width_hz: float,
        snr_db: float,
        spans: Sequence[Span],
    ) -> Candidate:
        low, high, half = min(centres), max(centres), round(width_hz / 2)
        bins = slice(survey.index(low), survey.index(high) + 1)
        return Candidate(
            id=-1,
            low_hz=low - half,
            high_hz=high + half,
            centre_hz=(low + high) // 2,
            snr_db=snr_db,
            peak_db=float(survey.max_db[bins].max()),
            duty=min(1.0, sum(s.seconds for s in spans) / survey.seconds),
            spans=tuple(spans),
            origin="fold",
            teeth=tuple(sorted(centres)),
        )

    def _hoppers(self, survey: Survey, candidates: Sequence[Candidate]) -> Iterator[Evidence]:
        free = [c for c in candidates if c.width_hz < NARROW_HZ and c.duty < QUIET]
        tried: set[int] = set()
        while left := [c for c in free if c.id not in tried]:
            alike = self._alike(self._bursts(left))
            if len(alike) < self.BURSTS:
                return
            members = yield from self._system(survey, alike, free)
            tried |= {b.candidate.id for b in alike}
            taken = {c.id for c in members}
            free = [c for c in free if c.id not in taken]

    def _bursts(self, candidates: Sequence[Candidate]) -> list[_Burst]:
        """Every burst once. A weak one is often found in several pieces beside each other."""
        usual = {c.id: _usual_length(c) for c in candidates}
        candidates = [c for c in candidates if 0 < usual[c.id] < 1.0]
        channel, numbers, last = 0, {}, None
        for c in sorted(candidates, key=lambda c: c.centre_hz):
            channel += last is not None and c.centre_hz - last > self.APART_HZ
            numbers[c.id], last = channel, c.centre_hz
        out: list[_Burst] = []
        latest: dict[int, _Burst] = {}
        pieces = [
            _Burst(s.start, s.seconds, c, numbers[c.id])
            for c in candidates
            for s in c.spans
            if s.seconds >= 0.3 * usual[c.id]  # noise adds very short ones
        ]
        for b in sorted(pieces, key=lambda b: (b.start, -b.length)):
            before = latest.get(b.channel)
            if before and b.start < before.start + 0.7 * before.length:
                continue
            latest[b.channel] = b
            out.append(b)
        return out

    def _alike(self, bursts: Sequence[_Burst]) -> list[_Burst]:
        """The largest set of bursts of about the same length, in order of time."""
        lengths = np.array([b.length for b in bursts])
        best = np.zeros(len(bursts), bool)
        for length in np.unique(lengths):
            same = np.abs(lengths - length) <= max(0.006, 0.3 * length)
            if same.sum() > best.sum():
                best = same
        return [b for b, same in zip(bursts, best, strict=True) if same]

    def _system(
        self, survey: Survey, bursts: Sequence[_Burst], candidates: Sequence[Candidate]
    ) -> Generator[Evidence, None, list[Candidate]]:
        """Reports one hopping signal, if there is one, and returns the candidates that are part of it."""
        starts = np.array([b.start for b in bursts])
        lengths = np.array([b.length for b in bursts])
        places = [b.channel for b in bursts]
        length = float(np.median(lengths))
        steps = np.diff(starts)
        moves = np.mean(np.diff(places) != 0)
        # one transmitter is on one channel at a time, though weak bursts are measured as longer than they are
        apart = np.mean(steps > 0.45 * length)
        if len(set(places)) < self.CHANNELS or moves < 0.7 or apart < 0.8:
            return []
        length = min(length, float(np.median(steps)))
        shortest = max(0.005, 0.6 * length)
        found = folding.cycle(
            starts.tolist(), places, 3 * shortest, survey.seconds, survey.burst_row_s
        )
        heard = {b.candidate.id: b.candidate for b in bursts}
        wide = float(np.median([c.width_hz for c in heard.values()]))
        cell_hz = GROUP * survey.bin_hz
        facts: dict[str, FactValue] = {}
        channels: list[folding.Channel] = []
        chance = 0.0
        if found:
            cycle, chance = found
            cycle, length, facts, channels = self._schedule(survey, cycle, length)
            facts["cycle"] = round(cycle, 5)
            wide = max([wide, *(c.width * cell_hz for c in channels)])
        if "slots" in facts:
            centres = [round(self._hz(survey, c.column)) for c in channels]
            members = self._members(survey, candidates, channels, facts, length)
        else:
            # Several devices of one model share a cycle too, but no slots. Their times then repeat, so the clock would
            # count each of them many times over.
            clock = None if found else folding.clock(starts.tolist(), shortest, 1.0)
            if clock is None:
                return []
            facts["hop"], chance = round(clock[0], 5), clock[1]
            centres = [
                round(np.median([b.candidate.centre_hz for b in bursts if b.channel == place]))
                for place in set(places)
            ]
            members = list(heard.values())
        members = members or list(heard.values())
        facts["channels"] = len(centres)
        spans = [Span(b.start, b.start + b.length) for b in bursts]
        whole = self._whole(survey, centres, wide, max(c.snr_db for c in members), spans)
        for target in (whole, *members):
            yield Evidence("hopping", Certainty.MEASURED, _score(chance), facts, target)
        return members

    def _members(
        self,
        survey: Survey,
        candidates: Sequence[Candidate],
        channels: Sequence[folding.Channel],
        facts: Mapping[str, FactValue],
        length: float,
    ) -> list[Candidate]:
        """The candidates that are on air only in the slots of the channel they are on."""
        cycle, hop = float(facts["cycle"]), float(facts["hop"])
        hz = np.array([self._hz(survey, c.column) for c in channels])
        aside = 0.3 * float(facts.get("spacing", 0.0))
        if not aside and hz.size > 1:
            # Small plans may not prove a frequency grid, but their nearest channel gap still bounds a piece.
            aside = min(float(np.diff(np.sort(hz)).min()) / 3, 2 * self.APART_HZ)
        aside = max(self.APART_HZ, aside)
        wide = np.array([0.7 * c.width * GROUP * survey.bin_hz for c in channels])
        slots = np.array([c.phase_s + length / 2 for c in channels])
        out = []
        for c in candidates:
            here = slots[np.abs(hz - c.centre_hz) < np.maximum(wide, max(aside, c.width_hz))]
            if not here.size or not c.spans:
                continue
            middle = np.array([(s.start + s.stop) / 2 for s in c.spans])
            weight = np.array([min(s.seconds, 1.5 * length) for s in c.spans])
            away = np.abs((np.subtract.outer(middle, here) + cycle / 2) % cycle - cycle / 2)
            right = away.min(axis=1) < max(0.7 * length, 0.6 * hop)
            if weight[right].sum() > 0.6 * weight.sum():
                out.append(c)
        return out

    def _hz(self, survey: Survey, column: float) -> float:
        return float(np.interp(column, np.arange(survey.burst_freqs.size), survey.burst_freqs))

    def _plan(
        self, survey: Survey, channels: Sequence[folding.Channel], cycle: float, length: float
    ) -> tuple[dict[str, FactValue], list[folding.Channel]]:
        """The slots, the spacing and the order, as far as they are clear, and the channels that fit them."""
        facts: dict[str, FactValue] = {}
        phases = np.array([c.phase_s for c in channels])
        hz = np.array([self._hz(survey, c.column) for c in channels])
        # A short cycle has fewer phases to prove a grid. Do not try slot sizes much shorter than a visit.
        share = 0.8 if cycle < folding.REPEATING_S else 0.6
        most = int(cycle / max(share * length, 0.002))
        numbers = np.arange(max(2, int(0.9 * len(channels))), most + 1)  # one or two may be false
        slot = folding.grid(phases.tolist(), cycle / numbers) if numbers.size else None
        steps = np.geomspace(10_000, 2_000_000, 6000)
        spacing = folding.grid(hz.tolist(), steps)
        if spacing:
            facts["spacing"] = round(spacing, -2)
        if slot is None:
            return facts, list(channels)
        slots = round(cycle / slot)
        facts |= {"hop": round(slot, 5), "slots": slots}
        step = spacing or 1.0
        rank = np.rint((hz - hz.min()) / step) if spacing else np.argsort(np.argsort(hz))
        # which slot is the first one is only a matter of when the recording began
        turn = np.angle(np.exp(2j * np.pi * phases / slot).mean()) / (2 * np.pi)
        slot_of = np.rint(phases / slot - turn).astype(int) % slots
        clearest: dict[int, int] = {}  # one channel in each slot
        for n in sorted(range(len(channels)), key=lambda n: channels[n].score):
            clearest[int(slot_of[n])] = n
        order = {at: int(rank[n]) for at, n in clearest.items()}
        facts["order"] = " ".join(str(order.get(n, "-")) for n in range(slots))
        return facts, [channels[n] for n in clearest.values()]

    def _visits(
        self,
        survey: Survey,
        train: folding.Train,
        hopper: Candidate,
        facts: Mapping[str, FactValue],
    ) -> bool:
        """Whether this is one channel of a hopping signal, which comes back to it in every cycle."""
        centre = self._hz(survey, (train.low + train.high - 1) / 2)
        cycle = float(facts.get("cycle", 0.0))
        skirt = 2 * self.APART_HZ
        if cycle and hopper.low_hz - skirt <= centre <= hopper.high_hz + skirt:
            turns = train.interval_s / cycle
            if turns > 0.99 and abs(turns - round(turns)) < 0.01:
                return True
        return any(abs(centre - hz) < self.APART_HZ for hz in hopper.teeth)

    def _target(
        self, survey: Survey, train: folding.Train, candidates: Sequence[Candidate]
    ) -> Candidate | None:
        """The candidate that these bursts belong to, or a new one. None if they are part of something else."""
        half = GROUP * survey.bin_hz / 2
        low = float(survey.burst_freqs[train.low]) - half
        high = float(survey.burst_freqs[train.high - 1]) + half
        reach = max(0.02, train.burst_s)
        best: tuple[float, Candidate] | None = None
        for c in candidates:
            if c.high_hz < low - 5000 or c.low_hz > high + 5000:
                continue
            on = np.mean(
                [any(s.start - reach < t < s.stop + reach for s in c.spans) for t in train.times]
            )
            if c.duty > QUIET or c.width_hz > NARROW_HZ:
                if on > 0.5:
                    return None  # a rhythm inside a signal that is on air most of the time
                continue
            if on > 0.3 and (best is None or on > best[0]):
                best = (float(on), c)
        if best:
            return best[1]
        bins = slice(survey.index(low), survey.index(high) + 1)
        spans = tuple(
            Span(max(0.0, t - train.burst_s / 2), min(survey.seconds, t + train.burst_s / 2))
            for t in train.times
        )
        return Candidate(
            id=-1,
            low_hz=round(low),
            high_hz=round(high),
            centre_hz=round((low + high) / 2),
            snr_db=train.snr_db,
            peak_db=float(survey.max_db[bins].max()),
            duty=len(spans) * train.burst_s / survey.seconds,
            spans=spans,
            origin="fold",
        )


DETECTORS = (Timing(),)
