"""What a source of samples can do."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

SETTLE_S = 0.05  # thrown away after tuning, while the radio settles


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


@dataclass(frozen=True, slots=True)
class Capture:
    samples: int
    dropped: int | None  # None: the driver cannot tell
    start: datetime
    elapsed: float  # seconds that passed while the samples arrived


class Source(Protocol):
    def describe(self) -> RadioInfo: ...

    def capture(
        self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
    ) -> Capture: ...

    def close(self) -> None: ...
