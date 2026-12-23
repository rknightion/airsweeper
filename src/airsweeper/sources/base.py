"""What a source of samples can do, and what the drivers share."""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Protocol

import numpy as np
from numpy.typing import NDArray

SETTLE_S = 0.05  # thrown away after tuning, while the radio settles
HELD_BYTES = 512_000_000  # samples that may wait for a slow disk: 12 s of an Airspy R2
TAIL_S = 1.0  # a program may hand over its last samples this much late
LEAST_S = 0.025  # samples arrive in blocks, so a shorter gap cannot be told from a late block
CRYSTAL = 300e-6  # most that the clock of a radio is out, with some to spare
RATE_ERROR = 0.1
AHEAD_S = (
    1.0  # samples cannot come before their time, but late ones that catch up look a little like it
)


class SourceError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class RadioInfo:
    driver: str
    low_hz: int
    high_hz: int
    rates: tuple[int, ...]  # best first
    usable: float  # share of the rate that is flat and free of aliases
    gains: tuple[float, ...]
    format: str


type Gaps = tuple[tuple[int, int], ...]  # place in the file, and how many samples are missing there


@dataclass(frozen=True, slots=True)
class Capture:
    samples: int
    dropped: int | None  # None: nobody checked
    start: datetime
    elapsed: float  # seconds that passed while the samples arrived
    gaps: Gaps = ()  # the places that are known; together they can be less than dropped


class Source(Protocol):
    def describe(self) -> RadioInfo: ...

    def capture(
        self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
    ) -> Capture: ...

    def close(self) -> None: ...


class Writer:
    """Writes in a thread of its own, so that a slow disk does not hold up the radio."""

    def __init__(self, out: BinaryIO, room: int = HELD_BYTES) -> None:
        self.problem: OSError | None = None
        self._out = out
        self._room = room
        self._given = self._done = 0
        self._waiting: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._run)
        self._thread.start()

    def full(self) -> bool:
        return self._given - self._done > self._room

    def put(self, data: bytes) -> None:
        self._given += len(data)
        self._waiting.put(data)

    def _run(self) -> None:
        while (data := self._waiting.get()) is not None:
            if self.problem is None:
                try:
                    self._out.write(data)
                except OSError as error:
                    self.problem = error
            self._done += len(data)

    def close(self) -> None:
        """Wait until everything is written."""
        self._waiting.put(None)
        self._thread.join()


class Pace:
    """Compares the samples that arrive with a steady clock. Time that passes without samples is loss.

    Samples can come late and then catch up, so only a delay that never goes away again counts. That takes a while to
    see, so nothing is said about the last second beyond what the driver itself reports.
    """

    def __init__(self, rate_hz: int, driver_tells: bool = False) -> None:
        self.rate_hz = rate_hz
        self.driver_tells = driver_tells
        self._kept = 0
        self._gaps: list[tuple[int, int]] = []  # as the driver reports them
        self._lost = 0
        self._seen: list[
            tuple[float, int, int]
        ] = []  # time, place in the file, samples with lost ones

    def add(self, count: int, at: float | None = None) -> None:
        """Samples arrived that go into the file."""
        self._kept += count
        now = time.monotonic() if at is None else at
        self._seen.append((now, self._kept, self._kept + self._lost))

    def lose(self, count: int) -> None:
        """Samples were lost for certain, just before the next that arrive."""
        if count:
            self._gaps.append((self._kept, count))
            self._lost += count

    def finish(self) -> tuple[int | None, Gaps]:
        """How many samples were lost, or None if that is not known, and where."""
        at, kept, count = np.array(self._seen, np.float64).reshape(-1, 3).T
        spent = at[-1] - at[0] if at.size else 0.0
        if at.size and count[-1] / self.rate_hz - spent > AHEAD_S:
            self._wrong_rate(count[-1] / spent if spent else float("inf"))
        checked = spent - TAIL_S
        if checked < 1:
            return (self._lost if self.driver_tells else None), tuple(self._gaps)
        at -= at[0]
        self._check_rate(at, count, int(checked))
        behind = at - count / self.rate_hz
        stays = np.minimum.accumulate(behind[::-1])[::-1]
        steps = np.diff(stays)[at[1:] <= checked]
        places = np.flatnonzero(steps > LEAST_S)
        rest = float(
            steps.sum() - steps[places].sum()
        )  # many small gaps, or only a clock that is a little out
        if rest <= 2 * LEAST_S + CRYSTAL * checked:
            rest = 0.0
        found = [(int(kept[i]), round(float(steps[i]) * self.rate_hz)) for i in places]
        lost = self._lost + sum(n for _, n in found) + round(rest * self.rate_hz)
        return lost, tuple(sorted(self._gaps + found))

    def _check_rate(self, at: NDArray[np.float64], count: NDArray[np.float64], whole: int) -> None:
        if whole < 4:
            return
        marks = count[np.searchsorted(at, np.arange(whole + 1), "right") - 1]
        usual = float(np.median(np.diff(marks)))  # one stall does not change it
        if abs(usual / self.rate_hz - 1) > RATE_ERROR:
            self._wrong_rate(usual)

    def _wrong_rate(self, real: float) -> None:
        raise SourceError(
            f"the radio gives {real / 1e6:.2f} million samples a second, not {self.rate_hz / 1e6:.2f}; it cannot do this rate, or the computer cannot keep up"
        )
