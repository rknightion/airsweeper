"""Country packs: band plans and reference tables, as data files."""

from __future__ import annotations

import itertools
import tomllib
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Any


@dataclass(frozen=True, slots=True)
class Band:
    low_hz: int
    high_hz: int
    name: str
    types: tuple[str, ...] = ()
    raster_hz: int = 0
    offset_hz: int = 0
    source: str = ""


@dataclass(frozen=True, slots=True)
class BandPlan:
    country: str
    bands: tuple[Band, ...]  # sorted, not overlapping

    def at(self, hz: int) -> Band | None:
        low, high = 0, len(self.bands)
        while low < high:
            middle = (low + high) // 2
            if self.bands[middle].high_hz <= hz:
                low = middle + 1
            else:
                high = middle
        if low < len(self.bands) and self.bands[low].low_hz <= hz:
            return self.bands[low]
        return None


def _band(raw: dict[str, Any]) -> Band:
    values = dict(raw)
    values["types"] = tuple(raw.get("types", ()))
    return Band(**values)


@cache
def _channels(country: str) -> list[tuple[int, int, str]]:
    entry = root(country) / "channels.toml"
    if not entry.is_file():
        return []
    groups = tomllib.loads(entry.read_text("utf-8"))["group"]
    return sorted((hz, g["slack_hz"], name) for g in groups for hz, name in g["channels"])


def channel(country: str, hz: int) -> str | None:
    """The name of the closest listed channel, if the frequency is on one."""
    near = [(abs(hz - at), name) for at, slack, name in _channels(country) if abs(hz - at) <= slack]
    return min(near)[1] if near else None


def root(country: str) -> Traversable:
    return files("airsweeper") / "data" / "packs" / country


def available() -> list[str]:
    packs = files("airsweeper") / "data" / "packs"
    return sorted(entry.name for entry in packs.iterdir() if entry.is_dir())


@cache
def bandplan(country: str) -> BandPlan:
    if country not in available():
        raise ValueError(f"no country pack {country!r}; there is: {', '.join(available())}")
    raw = tomllib.loads((root(country) / "bandplan.toml").read_text("utf-8"))
    bands = tuple(
        sorted(
            (_band(entry) for entry in raw.get("band", ())),
            key=lambda band: band.low_hz,
        )
    )
    for before, after in itertools.pairwise(bands):
        if before.high_hz > after.low_hz:
            raise ValueError(f"{country}: {before.name!r} overlaps {after.name!r}")
    return BandPlan(country, bands)
