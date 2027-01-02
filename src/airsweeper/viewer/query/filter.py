"""The filter object. A saved search, a link, a rule and an export all keep its JSON form.

It checks itself when it is made, and its JSON form refuses a name that it does not know. So no
part of a filter can be lost without an error.

Several values of one kind widen a search: two types mean either. Words, identities, tags, fields
and "has" narrow it: all of them must fit.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from airsweeper.viewer import content, ids
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.paging import stamp
from airsweeper.viewer.query.message import GROUPS

KINDS = ("call", "message", "frame", "signal")
CHECKS = ("passed", "failed", "none")
# Where a word can be looked for, by its public name.
PLACES = ("text", "said", "note", "name", "tag", "type", "place", "correction")
HAS = (
    "audio",
    "note",
    "tag",
    "favourite",
    "correction",
    "position",
    "transcript",
    "clip",
    "name",
    "raw",
    "readings",
)
TRANSCRIPT_STATES = ("done", "no_speech", "failed", "waiting", "not_allowed")
MODES = ("exact", "fuzzy")
_MOST_WORDS = 10
_MOST = 100
_LONGEST = 500
MAX_ALTERNATIVES = 8
MAX_LOGIC_DEPTH = 4
_MAX_ALTERNATIVE_VALUES = 100
_LOGIC = ("any_of", "all_of")
_DURATIONS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}


def wrong(message: str) -> Problem:
    return Problem("bad_filter", message)


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value or len(value) > _LONGEST:
        raise wrong(f"{name} must be text of up to {_LONGEST} characters.")
    return value.strip()


@dataclass(frozen=True, slots=True)
class Word:
    """A word or a phrase, anywhere in an item or in one place of it."""

    text: str
    place: str = ""
    wildcard: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "text", _text(self.text, "A word"))
        if not any(letter.isalnum() for letter in self.text):
            raise wrong(f"{self.text} has no letter or digit to look for.")
        if not isinstance(self.wildcard, bool) or (
            self.wildcard
            and (
                not self.text[0].isalnum()
                or not all(c.isalnum() or c in "*?" for c in self.text)
                or not 1 <= self.text.count("*") + self.text.count("?") <= 4
            )
        ):
            raise wrong(
                "Start a wildcard word with a letter or digit. Use up to four * or ? marks."
            )
        if self.place and self.place not in PLACES:
            raise wrong(f"Words can be looked for in {', '.join(PLACES)}.")


@dataclass(frozen=True, slots=True)
class Who:
    """A whole identity: scheme:network:value, or only its value on any system."""

    id: str = ""
    value: str = ""

    def __post_init__(self) -> None:
        if bool(self.id) == bool(self.value):
            raise wrong("An identity needs either its id or its value.")
        _text(self.id or self.value, "An identity")
        if self.id:
            object.__setattr__(self, "id", str(ids.Identity.parse(self.id)))


@dataclass(frozen=True, slots=True)
class Range:
    """From "low" up to but without "high". "above" leaves its edge out, and "upto" has it."""

    low: float | None = None
    high: float | None = None
    above: float | None = None
    upto: float | None = None

    def __post_init__(self) -> None:
        given = [v for v in (self.low, self.high, self.above, self.upto) if v is not None]
        if not given or any(
            isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v)
            for v in given
        ):
            raise wrong("A range needs numbers.")
        if any(abs(v) > 1e15 for v in given):
            raise wrong("This number is too large.")
        if (self.low is not None and self.above is not None) or (
            self.high is not None and self.upto is not None
        ):
            raise wrong("A range has one lower and one upper edge.")
        low, high = self.bottom, self.top
        if (
            low is not None
            and high is not None
            and (low > high or (low == high and not self.closed))
        ):
            raise wrong("The lower edge of a range must be below its upper edge.")

    @property
    def bottom(self) -> float | None:
        return self.above if self.low is None else self.low

    @property
    def top(self) -> float | None:
        return self.upto if self.high is None else self.high

    @property
    def closed(self) -> bool:
        return self.low is not None and self.upto is not None


@dataclass(frozen=True, slots=True)
class Exactly:
    """One frequency in Hz. A tolerance is given apart, and counts on both sides."""

    hz: int
    tolerance: int = 0

    def __post_init__(self) -> None:
        for value in (self.hz, self.tolerance):
            if type(value) is not int or not 0 <= value < 10**13:
                raise wrong("A frequency and its tolerance are whole numbers of hertz.")


@dataclass(frozen=True, slots=True)
class Field:
    """A decoder field equality or numeric comparison. A dot leads to a nested field."""

    name: str
    value: str | int | float | bool
    op: str = field(default="=", repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,60}(\.[A-Za-z0-9_-]{1,60}){0,5}", self.name
        ):
            raise wrong("A field has a name such as opcode or header.length.")
        if self.op not in ("=", "<", "<=", ">", ">="):
            raise wrong("A field comparison uses =, <, <=, > or >=.")
        if type(self.value) is int and abs(self.value) > 10**400:
            raise wrong("The value of a field is too large.")
        if self.op != "=" and (
            isinstance(self.value, bool)
            or not isinstance(self.value, int | float)
            or not -1e15 <= self.value <= 1e15
        ):
            raise wrong("A field comparison needs a finite number no larger than 1e15.")
        if isinstance(self.value, str):
            _text(self.value, "The value of a field")
        elif not isinstance(self.value, int | float) or (
            isinstance(self.value, float) and not math.isfinite(self.value)
        ):
            raise wrong("The value of a field is text, a number, true or false.")


def duration(value: str) -> int | None:
    """The number of seconds in a bounded, positive relative duration."""
    found = re.fullmatch(r"([1-9][0-9]{0,6})([mhdw])", value)
    if not found:
        return None
    seconds = int(found[1]) * _DURATIONS[found[2]]
    return seconds if seconds <= 366 * _DURATIONS["d"] else None


@dataclass(frozen=True, slots=True)
class Relative:
    """An unevaluated time window, so links and alerts keep its meaning."""

    key: str
    value: str
    zone: str = "Europe/London"

    def __post_init__(self) -> None:
        _text(self.value, "The relative time")
        _text(self.zone, "The time zone")
        if not (
            (self.key == "on" and self.value in ("today", "yesterday"))
            or (self.key in ("from", "last") and duration(self.value))
        ):
            raise wrong("Use on:today, on:yesterday, from:-24h or last:7d (up to 366 days).")
        try:
            ZoneInfo(self.zone)
        except (ValueError, OSError, KeyError) as error:
            raise wrong("The relative time needs a valid time zone.") from error

    def edges(self, now: datetime) -> tuple[datetime, datetime | None]:
        if self.key == "on":
            zone = ZoneInfo(self.zone)
            day = now.astimezone(zone).date() - timedelta(days=int(self.value == "yesterday"))
            return (
                datetime.combine(day, time(), zone).astimezone(UTC),
                datetime.combine(day + timedelta(days=1), time(), zone).astimezone(UTC),
            )
        now = now.astimezone(UTC)
        return now - timedelta(
            seconds=duration(self.value) or 0
        ), now if self.key == "last" else None


def _records(make: Callable[..., Any]) -> Callable[[Any, str], Any]:
    names = {field.name for field in fields(make)}  # ty: ignore[invalid-argument-type]

    def read(value: Any, name: str) -> Any:
        if not isinstance(value, dict) or not value.keys() <= names:
            raise wrong(f"Each of {name} is an object with {', '.join(sorted(names))}.")
        try:
            return make(**value)
        except TypeError as error:
            raise wrong(f"Something is missing in {name}.") from error

    return read


def _one_of(choices: tuple[str, ...]) -> Callable[[Any, str], str]:
    def read(value: Any, name: str) -> str:
        if value not in choices:
            raise wrong(f"{name} can be {', '.join(choices)}.")
        return value

    return read


def _recording(value: Any, name: str) -> str:
    return ids.recording(_text(value, name)).hex


def _frequency(value: Any, name: str) -> Exactly | Range:
    if isinstance(value, dict) and "hz" in value:
        return _records(Exactly)(value, name)
    return _records(Range)(value, name)


def _time(value: Any, name: str) -> datetime:
    try:
        time = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        if time.tzinfo:
            return time.astimezone(UTC)
    except TypeError, ValueError, OverflowError:
        pass
    raise wrong(f"{name} must be a time with its zone, such as 2025-01-01T20:00Z.")


def _flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise wrong(f"{name} is either true or false.")
    return value


def _area(value: Any, name: str) -> tuple[float, ...]:
    size = 4 if name == "bbox" else 3
    if (
        not isinstance(value, list | tuple)
        or len(value) != size
        or not all(type(v) in (int, float) and -1e6 <= v <= 1e6 for v in value)
    ):
        raise wrong(f"{name} needs {size} finite numbers.")
    if name == "bbox":
        west, south, east, north = value
        if not (
            -180 <= west <= 180
            and -180 <= east <= 180
            and west != east
            and -90 <= south < north <= 90
        ):
            raise wrong("Use west,south,east,north in degrees for bbox.")
    else:
        lat, lon, km = value
        if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 0 < km <= 20100):
            raise wrong("Use latitude,longitude and a positive radius of up to 20100 km for near.")
    return tuple(map(float, value))


# How each part is read. The names are those of the JSON form.
_LISTS: dict[str, Callable[[Any, str], Any]] = {
    "words": _records(Word),
    "exclude_words": _records(Word),
    "exclude_tags": _text,
    "exclude_types": _text,
    "identities": _records(Who),
    "roles": _text,
    "frequencies": _frequency,
    "types": _text,
    "kinds": _one_of(KINDS),
    "checks": _one_of(CHECKS),
    "receivers": _text,
    "recordings": _recording,
    "decoders": _text,
    "frame_types": _text,
    "modulations": _text,
    "signal_groups": _text,
    "fields": _records(Field),
    "readings": _records(Field),
    "tags": _text,
    "has": _one_of(HAS),
    "exclude_identities": _records(Who),
    "exclude_kinds": _one_of(KINDS),
    "exclude_checks": _one_of(CHECKS),
    "exclude_receivers": _text,
    "exclude_recordings": _recording,
    "exclude_decoders": _text,
    "exclude_frame_types": _text,
    "exclude_modulations": _text,
    "exclude_signal_groups": _text,
    "exclude_fields": _records(Field),
    "exclude_readings": _records(Field),
    "exclude_has": _one_of(HAS),
    "collections": _text,
    "transcript_states": _one_of(TRANSCRIPT_STATES),
    "band_ranges": _records(Range),
    "protections": _one_of(content.TIERS),
    "exclude_protections": _one_of(content.TIERS),
}
_SINGLE: dict[str, Callable[[Any, str], Any]] = {
    "mode": _one_of(MODES),
    "bbox": _area,
    "near": _area,
    "from": _time,
    "to": _time,
    "snr_db": _records(Range),
    "level_db": _records(Range),
    "width_hz": _records(Range),
    "seconds": _records(Range),
    "encrypted": _flag,
    "message_group": _one_of(GROUPS),
    "checked_clear": _flag,
    "call_visibility": _one_of(("visible", "hidden", "all")),
    "historical": _flag,
    "routine": _flag,
    "exclude_encrypted": _flag,
    "relative": _records(Relative),
}
NEGATED = frozenset(
    name.removeprefix("exclude_") for name in (*_LISTS, *_SINGLE) if name.startswith("exclude_")
)
_PYTHON = {"from": "start", "to": "end"}  # "from" cannot be a name in Python


@dataclass(frozen=True, slots=True, kw_only=True)
class Filter:
    words: tuple[Word, ...] = ()
    exclude_words: tuple[Word, ...] = ()
    exclude_tags: tuple[str, ...] = ()
    exclude_types: tuple[str, ...] = ()
    bbox: tuple[float, ...] | None = None
    near: tuple[float, ...] | None = None
    mode: str = "exact"
    identities: tuple[Who, ...] = ()
    roles: tuple[str, ...] = ()  # of the identities; any role without them
    frequencies: tuple[Exactly | Range, ...] = ()
    types: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()  # "none" is an item without a check, which is not a failed one
    receivers: tuple[str, ...] = ()
    recordings: tuple[str, ...] = ()
    decoders: tuple[str, ...] = ()  # a name, or name/version
    frame_types: tuple[str, ...] = ()
    modulations: tuple[str, ...] = ()
    signal_groups: tuple[str, ...] = ()
    fields: tuple[Field, ...] = ()
    readings: tuple[Field, ...] = ()
    tags: tuple[str, ...] = ()
    has: tuple[str, ...] = ()
    protections: tuple[str, ...] = ()
    start: datetime | None = None
    end: datetime | None = None  # left out itself
    snr_db: Range | None = None
    level_db: Range | None = None
    width_hz: Range | None = None
    seconds: Range | None = None
    encrypted: bool | None = None
    call_visibility: str | None = None
    historical: bool = False  # only calls for which grouping is unavailable
    message_group: str | None = None  # messages, address-only pages, pager batches or reports
    checked_clear: bool = False
    routine: bool = False  # show routine frames too
    exclude_identities: tuple[Who, ...] = field(default=(), repr=False)
    exclude_kinds: tuple[str, ...] = field(default=(), repr=False)
    exclude_checks: tuple[str, ...] = field(default=(), repr=False)
    exclude_receivers: tuple[str, ...] = field(default=(), repr=False)
    exclude_recordings: tuple[str, ...] = field(default=(), repr=False)
    exclude_decoders: tuple[str, ...] = field(default=(), repr=False)
    exclude_frame_types: tuple[str, ...] = field(default=(), repr=False)
    exclude_modulations: tuple[str, ...] = field(default=(), repr=False)
    exclude_signal_groups: tuple[str, ...] = field(default=(), repr=False)
    exclude_fields: tuple[Field, ...] = field(default=(), repr=False)
    exclude_readings: tuple[Field, ...] = field(default=(), repr=False)
    exclude_has: tuple[str, ...] = field(default=(), repr=False)
    exclude_protections: tuple[str, ...] = field(default=(), repr=False)
    exclude_encrypted: bool | None = field(default=None, repr=False)
    collections: tuple[str, ...] = field(default=(), repr=False)
    transcript_states: tuple[str, ...] = field(default=(), repr=False)
    band_ranges: tuple[Range, ...] = field(default=(), repr=False)
    relative: Relative | None = field(default=None, repr=False)
    any_of: tuple[Filter, ...] = field(default=(), repr=False)
    all_of: tuple[Filter, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        for name, read in _LISTS.items():
            values = getattr(self, name)
            if not isinstance(values, list | tuple) or len(values) > _MOST:
                raise wrong(f"{name} is a list of up to {_MOST} values.")
            made = [
                v if isinstance(v, Word | Who | Exactly | Range | Field) else read(v, name)
                for v in values
            ]
            # By its text, because 1 and true are equal in Python.
            object.__setattr__(self, name, tuple({repr(_plain(one)): one for one in made}.values()))
        for name, read in _SINGLE.items():
            own = _PYTHON.get(name, name)
            value = getattr(self, own)
            if value is not None and not (
                isinstance(value, Range) or (name == "relative" and isinstance(value, Relative))
            ):
                object.__setattr__(self, own, read(value, name))
        for key, least in (("any_of", 2), ("all_of", 1)):
            groups = getattr(self, key)
            if not isinstance(groups, list | tuple) or (
                groups and not least <= len(groups) <= MAX_ALTERNATIVES
            ):
                raise wrong(f"{key} requires {least} to {MAX_ALTERNATIVES} filters.")
            branches = tuple(
                part if isinstance(part, Filter) else self._read(part, depth=1) for part in groups
            )
            if any(part.mode != "exact" or not part.json() for part in branches):
                raise wrong("A group needs a non-empty filter without its own mode.")
            object.__setattr__(self, key, branches)
        nodes = tuple(self.nodes())
        if len(nodes) > 1 and (
            self._cost() > MAX_ALTERNATIVES
            or sum(
                sum(
                    len(value) if isinstance(value, list) else 1
                    for value in part._own_json().values()
                )
                for part in nodes
            )
            > _MAX_ALTERNATIVE_VALUES
        ):
            raise wrong(
                f"A search takes up to {MAX_ALTERNATIVES} alternatives and {_MAX_ALTERNATIVE_VALUES} grouped values."
            )
        words = {
            (one, neg)
            for part in nodes
            for neg, group in enumerate((part.words, part.exclude_words))
            for one in group
        }
        identities = {
            (one, neg)
            for part in nodes
            for neg, group in enumerate((part.identities, part.exclude_identities))
            for one in group
        }
        if (
            len(self.words) + len(self.exclude_words) > _MOST_WORDS
            or len(words) > _MOST_WORDS
            or len(self.identities) + len(self.exclude_identities) > _MOST_WORDS
            or len(identities) > _MOST_WORDS
        ):
            raise wrong(f"A search takes up to {_MOST_WORDS} words and {_MOST_WORDS} identities.")
        if self.roles and not self.identities:
            raise wrong("A role needs an identity, such as id:EX-101 role:sender.")
        if self.start and self.end and self.start >= self.end:
            raise wrong("The start of the time range must be before its end.")
        if self.relative and (self.start or (self.end and self.relative.key != "from")):
            raise wrong("A relative window and an absolute time give the same edge twice.")

    def nodes(self, depth: int = 0) -> Iterator[Filter]:
        """Walk this filter and every boolean group exactly once."""
        if depth > 2 * MAX_LOGIC_DEPTH + 1:
            raise wrong(f"A search can nest up to {MAX_LOGIC_DEPTH} groups.")
        yield self
        for part in (*self.any_of, *self.all_of):
            yield from part.nodes(depth + 1)

    def _cost(self) -> int:
        cost = sum(part._cost() for part in self.any_of) or 1
        for part in self.all_of:
            cost *= part._cost()
        return cost

    def at(self, now: datetime) -> Filter:
        """Evaluate each relative window using the same time, without changing the saved query."""
        if not self.relative and not self.any_of and not self.all_of:
            return self
        start, end = self.relative.edges(now) if self.relative else (self.start, self.end)
        return replace(
            self,
            start=start,
            end=end or self.end,
            relative=None,
            any_of=tuple(branch.at(now) for branch in self.any_of),
            all_of=tuple(branch.at(now) for branch in self.all_of),
        )

    def json(self) -> dict[str, Any]:
        """Only what is set, always in the same order."""
        found = self._own_json()
        for key in _LOGIC:
            if groups := getattr(self, key):
                found[key] = [branch.json() for branch in groups]
        return found

    def _own_json(self) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for name in (*_LISTS, *_SINGLE):
            value = getattr(self, _PYTHON.get(name, name))
            if (
                value in ((), None, False) and name not in ("encrypted", "exclude_encrypted")
            ) or value is None:
                continue
            if name == "mode" and value == "exact":
                continue
            found[name] = _plain(value)
        return found

    @classmethod
    def read(cls, value: Any) -> Filter:
        """Make a filter from its JSON form, as text or as an object."""
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (ValueError, RecursionError) as error:
                raise wrong("The filter is not JSON.") from error
        return cls._read(value)

    @classmethod
    def _read(cls, value: Any, *, depth: int = 0, budget: list[int] | None = None) -> Filter:
        budget = [32] if budget is None else budget
        budget[0] -= 1
        if budget[0] < 0:
            raise wrong("A filter can have up to 32 groups.")
        if depth > 2 * MAX_LOGIC_DEPTH + 1:
            raise wrong(f"A search can nest up to {MAX_LOGIC_DEPTH} groups.")
        if not isinstance(value, dict):
            raise wrong("A filter is a JSON object.")
        allowed = _LISTS.keys() | _SINGLE.keys() | set(_LOGIC)
        if depth:
            allowed.discard("mode")
        if unknown := value.keys() - allowed:
            raise wrong(f"A filter has no part called {', '.join(sorted(unknown))}.")
        parts = {_PYTHON.get(name, name): part for name, part in value.items()}
        for key in _LOGIC:
            if key in parts:
                groups = parts[key]
                if not isinstance(groups, list | tuple) or not 1 <= len(groups) <= MAX_ALTERNATIVES:
                    raise wrong(
                        f"{key} needs a non-empty list of up to {MAX_ALTERNATIVES} filters."
                    )
                parts[key] = tuple(
                    cls._read(part, depth=depth + 1, budget=budget) for part in groups
                )
        return cls(**parts)

    def join(self, other: Filter) -> Filter:
        """Both filters at once, as for the box and the buttons."""
        mine, more = self.json(), other.json()
        for name, value in more.items():
            if name in (
                "words",
                "identities",
                "fields",
                "readings",
                "tags",
                "has",
                "collections",
            ) or (name in _LISTS and name.startswith("exclude_")):
                mine[name] = mine.get(name, []) + value
            elif mine.setdefault(name, value) != value:
                raise Problem(
                    "set_twice", f"The box and the buttons give different values for {name}."
                )
        return Filter.read(mine)


def _plain(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_plain(one) for one in value]
    if isinstance(value, datetime):
        return stamp(value)
    if isinstance(value, Exactly):
        return {"hz": value.hz, "tolerance": value.tolerance}
    if isinstance(value, Word | Who | Range | Field | Relative):
        parts = {field.name: getattr(value, field.name) for field in fields(value)}
        return {
            name: part
            for name, part in parts.items()
            if (part not in ("", None) or (name == "value" and isinstance(value, Field)))
            and not (name == "wildcard" and not part)
            and not (name == "op" and part == "=")
        }
    return value
