"""Country packs: band plans and reference tables, as data files."""

from __future__ import annotations

import itertools
import tomllib
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

from airsweeper.config import ConfigError, read_table
from airsweeper.taxonomy import load as load_types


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


def bandplan(country: str, path: Path | None = None) -> BandPlan:
    """Load the selected band plan. A local file replaces only the pack's bands."""
    if path is None:
        return _bundled_bandplan(country)
    _check_country(country)
    return _read_bandplan(path, "custom")


def _check_country(country: str) -> None:
    countries = available()
    if country not in countries:
        raise ConfigError(f"no country pack {country!r}; there is: {', '.join(countries)}")


@cache
def _bundled_bandplan(country: str) -> BandPlan:
    _check_country(country)
    return _read_bandplan(root(country) / "bandplan.toml", country)


def _read_bandplan(path: Traversable, country: str) -> BandPlan:
    try:
        if not path.is_file():
            raise ConfigError(f"{path}: band plan file not found or not a regular file")
        text = path.read_text("utf-8")
    except OSError as error:
        raise ConfigError(f"{path}: {error.strerror or error}") from error
    except UnicodeError as error:
        raise ConfigError(f"{path}: {error}") from error
    try:
        raw = tomllib.loads(text)
    except (ValueError, RecursionError) as error:
        raise ConfigError(f"{path}: {error}") from error
    if unknown := sorted(raw.keys() - {"band"}):
        raise ConfigError(f"{path}: unknown setting {', '.join(unknown)}")
    entries = raw.get("band")
    if not isinstance(entries, list) or not entries:
        raise ConfigError(f"{path}: add at least one [[band]] table")
    taxonomy = load_types()
    bands: list[tuple[int, Band]] = []
    for index, entry in enumerate(entries, 1):
        where = f"{path}: band #{index}"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be a table")
        band = read_table(Band, entry, where)
        if not 0 <= band.low_hz < band.high_hz:
            raise ConfigError(f"{where}: need 0 <= low_hz < high_hz")
        if not band.name.strip():
            raise ConfigError(f"{where}: name must not be blank")
        if band.raster_hz < 0:
            raise ConfigError(f"{where}: raster_hz must not be negative")
        if band.offset_hz and not band.raster_hz:
            raise ConfigError(f"{where}: offset_hz needs a positive raster_hz")
        for type_id in band.types:
            if type_id not in taxonomy:
                raise ConfigError(f"{where}: unknown type {type_id!r}; see airsweeper detectors")
        bands.append((index, band))
    bands.sort(key=lambda item: item[1].low_hz)
    for (first, before), (second, after) in itertools.pairwise(bands):
        if before.high_hz > after.low_hz:
            raise ConfigError(
                f"{path}: band #{first} ({before.name!r}) overlaps band #{second} ({after.name!r})"
            )
    return BandPlan(country, tuple(band for _, band in bands))
