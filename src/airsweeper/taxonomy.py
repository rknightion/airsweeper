"""The list of signal types, read from data/types/*.toml."""

from __future__ import annotations

import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cache
from importlib.resources import files
from typing import Any

from airsweeper.model import NAMED_BY


@dataclass(frozen=True, slots=True)
class SignalType:
    id: str
    label: str
    family: str
    kind: str  # signal, interference or artefact
    description: str
    parent: str | None = None
    recognition: str = "detector"  # or "none": listed, but nothing can recognise it yet
    reason: str = ""
    widths_hz: tuple[int, int] | None = None
    waveform: frozenset[str] = frozenset()
    wide: bool = False
    general: bool = False  # only says what kind of signal it is; any exact type is a better name
    timing: bool = False  # only says when it is on air; any other type of signal is a better name
    told_by: str = ""  # one of model.NAMED_BY: what a name rests on when no checksum confirms it
    preamble_s: float = 0.0  # shortest continuous burst for a band-plan suggestion
    settings: bool = False  # told from its parent only by its settings, and named in its place


@dataclass(frozen=True, slots=True)
class Quality:
    """How well the benchmark says a type is recognised."""

    experimental: bool = True  # its name was given wrongly too often, or was never measured
    weak: bool = False  # misses more than one in ten at 15 dB; the names it does give are sound
    floor: float = -1.0  # -1: not checked in CI
    false_limit: float = 0.01
    tested: str = "untested"
    crosscheck: str = ""


KINDS = {"signal", "interference", "artefact"}
RECOGNITION = {"detector", "none"}


class Taxonomy(Mapping[str, SignalType]):
    def __init__(self, types: dict[str, SignalType], quality: dict[str, Quality]) -> None:
        self._types = types
        self.quality = quality

    def __getitem__(self, key: str) -> SignalType:
        return self._types[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._types)

    def __len__(self) -> int:
        return len(self._types)

    def ancestors(self, type_id: str) -> list[str]:
        out: list[str] = []
        parent = self._types[type_id].parent
        while parent:
            out.append(parent)
            parent = self._types[parent].parent
        return out

    def is_a(self, type_id: str, other: str) -> bool:
        """True when type_id is other or one of its children."""
        return type_id == other or other in self.ancestors(type_id)

    def related(self, first: str, second: str) -> bool:
        return self.is_a(first, second) or self.is_a(second, first)

    def experimental(self, type_id: str) -> bool:
        return self.quality.get(type_id, Quality()).experimental

    def uncapped(self) -> Taxonomy:
        """The same list with no type marked experimental, for measuring quality."""
        ids = self._types
        return Taxonomy(
            ids, {t: replace(self.quality.get(t, Quality()), experimental=False) for t in ids}
        )


def _parse(type_id: str, family: str, raw: dict[str, Any]) -> SignalType:
    if raw["kind"] not in KINDS:
        raise ValueError(f"{type_id}: unknown kind {raw['kind']!r}")
    if raw.get("recognition", "detector") not in RECOGNITION:
        raise ValueError(f"{type_id}: unknown recognition {raw['recognition']!r}")
    if raw.get("told_by", "") not in {"", *NAMED_BY}:
        raise ValueError(f"{type_id}: unknown told_by {raw['told_by']!r}")
    widths = raw.get("widths_hz")
    return SignalType(
        id=type_id,
        label=raw["label"],
        family=family,
        kind=raw["kind"],
        description=raw["description"],
        parent=raw.get("parent"),
        recognition=raw.get("recognition", "detector"),
        reason=raw.get("reason", ""),
        widths_hz=(int(widths[0]), int(widths[1])) if widths else None,
        waveform=frozenset(raw.get("waveform", ())),
        wide=raw.get("wide", False),
        general=raw.get("general", False),
        timing=raw.get("timing", False),
        preamble_s=raw.get("preamble_s", 0.0),
        settings=raw.get("settings", False),
        told_by=raw.get("told_by", ""),
    )


@cache
def load() -> Taxonomy:
    types: dict[str, SignalType] = {}
    quality: dict[str, Quality] = {}
    root = files("airsweeper") / "data"
    for entry in sorted((root / "types").iterdir(), key=lambda e: e.name):
        if not entry.name.endswith(".toml"):
            continue
        family = entry.name.removesuffix(".toml")
        for type_id, raw in tomllib.loads(entry.read_text("utf-8")).items():
            if type_id in types:
                raise ValueError(f"{type_id} is listed twice")
            types[type_id] = _parse(type_id, family, raw)
    quality_dir = root / "quality"
    if quality_dir.is_dir():
        for entry in quality_dir.iterdir():
            if entry.name.endswith(".toml"):
                for type_id, raw in tomllib.loads(entry.read_text("utf-8")).items():
                    quality[type_id] = Quality(**raw)
    for item in types.values():
        if item.parent and item.parent not in types:
            raise ValueError(f"{item.id}: parent {item.parent!r} is not listed")
    return Taxonomy(types, quality)
