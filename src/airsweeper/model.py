"""The types that pass between the stages of an analysis.

Frequencies of candidates and recordings are whole Hz. Times are seconds from the start of the recording. Levels are dB
relative to full scale. A signal-to-noise ratio is signal power over noise power inside the candidate's own width.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Literal

_NUMBERS = re.compile(r"(\d{1,3}|-)( (\d{1,3}|-)){0,999}")

type FactValue = float | int | bool | str

FOUND_BY = {  # how the search came to a signal
    "steady": "the average or the peaks of the whole recording",
    "burst": "strong bursts",
    "scan": "the scan for weak, short bursts",
    "fold": "a clock in the times of bursts",
    "detector": "a detector's own search",
}
NAMED_BY = {  # what a name rests on
    "checksum": "a checksum or error-correcting code",
    "decoder": "a decoder program",
    "marker": "a known start marker or sync pattern",
    "prefix": "its cyclic prefix or sync signals",
    "chirp": "its chirps",
    "tones": "its tones",
    "rate": "its symbol rate",
    "timing": "the timing of its bursts",
    "spacing": "the equal spacing of its lines",
    "shape": "the shape of its spectrum and envelope",
    "settings": "its channel and settings",
    "place": "its place beside the centre or another signal",
    "band-plan": "its shape and the band plan",
}


class Certainty(IntEnum):
    UNKNOWN = 0
    LIKELY = 1
    MEASURED = 2
    DECODED = 3


@dataclass(frozen=True, slots=True)
class Span:
    """A time on air."""

    start: float
    stop: float

    @property
    def seconds(self) -> float:
        return self.stop - self.start


@dataclass(frozen=True, slots=True)
class Candidate:
    """A patch of frequency and time with more energy than the noise."""

    id: int  # -1 from a slice detector; the core gives it a number
    low_hz: int
    high_hz: int
    centre_hz: int
    snr_db: float
    peak_db: float
    duty: float
    spans: tuple[Span, ...]
    origin: Literal["steady", "burst", "scan", "fold", "detector"] = "steady"  # see FOUND_BY
    teeth: tuple[int, ...] = ()

    @property
    def width_hz(self) -> int:
        return self.high_hz - self.low_hz

    @property
    def on_air_s(self) -> float:
        return sum(span.seconds for span in self.spans)

    @property
    def longest_s(self) -> float:
        return max((span.seconds for span in self.spans), default=0.0)


def overlap_s(first: Sequence[Span], second: Sequence[Span]) -> float:
    """Seconds shared by two time-ordered sets of non-overlapping spans."""
    both, i, j = 0.0, 0, 0
    while i < len(first) and j < len(second):
        both += max(0.0, min(first[i].stop, second[j].stop) - max(first[i].start, second[j].start))
        if first[i].stop < second[j].stop:
            i += 1
        else:
            j += 1
    return both


def shared_time(first: Sequence[Span], second: Sequence[Span]) -> float:
    """Time when both are on air, as a share of the time when either is."""
    both = overlap_s(first, second)
    either = sum(s.seconds for s in first) + sum(s.seconds for s in second) - both
    return both / either if either > 0 else 0.0


@dataclass(frozen=True, slots=True)
class Fact:
    """What a declared fact may hold: a number in a range, a flag, one of a list of words, or a row of small numbers."""

    unit: str = ""
    low: float | None = None
    high: float | None = None
    flag: bool = False
    words: frozenset[str] = frozenset()
    numbers: bool = False  # such as "3 0 - 1", at most 1,000 of up to 3 digits; a dash is not known

    def allows(self, value: object) -> bool:
        if self.numbers:
            return isinstance(value, str) and bool(_NUMBERS.fullmatch(value))
        if self.words:
            return isinstance(value, str) and value in self.words
        if self.flag:
            return isinstance(value, bool)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return False
        return (self.low is None or value >= self.low) and (self.high is None or value <= self.high)


CARRIES = Fact(words=frozenset({"voice", "data", "control", "paging", "position", "idle", "mixed"}))
SHARED_FACTS: Mapping[str, Fact] = {"carries": CARRIES, "encrypted": Fact(flag=True)}


@dataclass(frozen=True, slots=True)
class Evidence:
    """One detector's statement about one candidate."""

    type: str
    certainty: Certainty
    score: float = 0.0
    facts: Mapping[str, FactValue] = field(default_factory=dict)
    candidate: Candidate | None = None
    content: tuple[str, ...] = ()
    covers: tuple[int, int] | None = None  # Hz; other candidates in here are parts of this signal


@dataclass(frozen=True, slots=True)
class Measurements:
    """What the core measures on every examined signal, whatever it turns out to be."""

    occupied_hz: float
    burst_s: float
    repeat_s: float | None
    envelope_cv: float
    carrier_fraction: float
    deviation_hz: float
    levels: int
    line_hz: float | None
    line_db: float
    waveform: frozenset[str]


@dataclass(frozen=True, slots=True)
class Finding:
    """Evidence with the detector that gave it, after the core has checked it."""

    detector: str
    version: int
    evidence: Evidence | None = None
    error: str | None = None


def score_db(margin_db: float) -> float:
    """Score for a measurement in dB: 0 at its threshold, 1 at 10 dB or more above it."""
    return min(1.0, max(0.0, margin_db / 10.0))


def score_count(count: int, needed: int) -> float:
    """Score for a counted check: 0 at the needed count, 1 at ten times that count."""
    return min(1.0, max(0.0, (count - needed) / (9.0 * max(1, needed))))
