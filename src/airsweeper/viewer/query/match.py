"""Turn a filter into the one SQL condition that decides what matches.

Every page, count, frozen list, rule and export uses "where" from here. walk.py may look for items
in a cheaper table first, but it always lets this condition decide. So a filter cannot be lost on
the way, whichever table was read.

Routine frames are left out unless the filter asks for them. A word search can find a checked
frame by its decoded label. A frame with an owner edit is shown whenever the filter has words,
an identity or an edit.

What the owner wrote (names, tags, notes and corrections) is always read from the edits themselves.
The search rows hold copies of it, which can be older than the last edit, so nothing here uses them.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from functools import cache
from typing import Any

from psycopg import AsyncConnection

from airsweeper.viewer import content, fields, ids, refresh
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.paging import stamp
from airsweeper.viewer.query.filter import PLACES, Exactly, Field, Filter, Range, Who, Word
from airsweeper.viewer.query.message import CONDITIONS as MESSAGE_GROUPS
from airsweeper.viewer.refresh import search_items
from airsweeper.viewer.refresh.trunked import SYSTEMS as _SYSTEMS

STRONG_DB = 30  # the loader keeps an index of items from this strength on
# The columns of a search row that come from the item itself, by the public name of the place.
COLUMNS = {"text": "text", "said": "transcript", "type": "title", "place": "place"}
_EDITED = "EXISTS(SELECT FROM viewer.edit d WHERE d.item=v.id{})"
_ITEM = "EXISTS(SELECT FROM viewer.item v WHERE v.recording=r.uid AND v.key=e.event_key AND {})"
# A regroup can change a call in place. Check freshness on the indexed branch
# only: an independent correction or party may still match the same event.
# As a value and not as EXISTS: with OR around it, the search extension cannot plan the latter.
_ROW = """coalesce((SELECT {} FROM viewer_derived.search_item s
    WHERE s.recording=r.uid AND s.uid=e.uid AND s.event=e.id AND s.t=e.t),false)"""
# OFFSET 0 keeps PostgreSQL from reading every link of a busy identity at once.
_PARTY = """EXISTS(SELECT FROM event_party x
    WHERE x.event_id=e.id AND x.party_id IN ({}){} OFFSET 0)"""
_SHAPE = "EXISTS(SELECT FROM signal_shape h WHERE h.event_id=e.id AND {})"
# Keep the event indexes available to the outer query. Not every event has a call.
_CLEAR = f"""(SELECT NOT {content.ENCRYPTED} FROM (VALUES (1)) AS one
    LEFT JOIN call c ON c.event_id=e.id)"""
# The edits walker starts with v alone. Resolve its key afresh, as on the item panel.
_CLEAR_EDIT = f"""EXISTS(SELECT FROM recording r JOIN event e ON e.recording_id=r.id
    LEFT JOIN call c ON c.event_id=e.id WHERE r.uid=v.recording AND e.uid=left(v.key,32)::uuid
    AND e.event_key=v.key AND NOT {content.ENCRYPTED})"""
# Measurements of a signal have columns of their own, and are not repeated in its fields.
_SHAPES = ("symbol_rate", "deviation_hz", "sync", "layout", "frame_bits", "repeat_seconds")
# One canonical channel subject per system, with every recorded spelling kept for older names.
_PROTOCOL_ALIASES = {alias: aliases for aliases in _SYSTEMS.values() for alias in aliases}


@dataclass(frozen=True, slots=True)
class Person:
    """An identity that a word or an identity filter means, by its value or by its name."""

    party: int
    number: int | None  # in viewer_derived.identity; none until the worker has seen it
    scheme: str
    value: str
    name: str | None
    network: str = ""
    stored: str | None = None

    @property
    def id(self) -> str:
        return str(ids.Identity(self.scheme, self.value, self.network))


@dataclass(slots=True)
class Term:
    """A word or an identity. An item fits if its text or an edit has the word, or by a person."""

    asked: Word | Who
    people: list[Person]
    called: set[str] = field(default_factory=set)  # identities whose name from the owner has it
    columns: dict[str, str] = field(default_factory=dict)  # SQL over s, by place
    edits: dict[str, str] = field(default_factory=dict)  # SQL over v (viewer.item), by place

    @property
    def words(self) -> str:
        return f"({' OR '.join(self.columns.values())})" if self.columns else ""

    @property
    def live_columns(self) -> dict[str, str]:
        """A cached word must not find a frame or call whose payload is now withheld."""
        shown = dict(self.columns)
        for place in shown.keys() & {"text", "said"}:
            shown[place] = f"(NOT e.encrypted AND ({shown[place]}))"
        if "place" in shown:
            shown["place"] = (
                f"((e.kind<>'frame' OR NOT {search_items.FRAME_PLACE_HIDDEN}) AND ({shown['place']}))"
            )
        return shown

    @property
    def marks(self) -> dict[str, str]:
        """SQL over e, r and s that says whether the word is in a place."""
        found = self.live_columns | {place: _ITEM.format(sql) for place, sql in self.edits.items()}
        return {place: found[place] for place in PLACES if place in found}


@dataclass(slots=True)
class Match:
    filter: Filter
    marker: int | None
    params: dict[str, Any] = field(default_factory=dict)
    document: int | None = None
    conditions: list[str] = field(default_factory=list)
    received: list[str] = field(default_factory=list)  # the same, without corrected fields
    unproven: list[str] = field(default_factory=list)  # what a search row does not settle itself
    terms: list[Term] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)  # over s; can only leave out what cannot match
    edits: list[str] = field(default_factory=list)  # over v (viewer.item)
    corrected: list[str] = field(default_factory=list)  # over v, one for each decoder field
    touched: list[str] = field(default_factory=list)  # over v; edits that can make an item fit
    kinds: tuple[str, ...] | None = None  # of the items to look at; None for every kind
    position: str = ""  # geographic restriction over o, for the position walker too
    lookup_recording: bool = False  # keep the event scan in time order for expensive filters
    nothing: bool = False  # some part of the filter fits no item at all
    notes: list[str] = field(default_factory=list)
    ranks: dict[Word, list[str]] = field(default_factory=dict)
    frame_visible: str = "FALSE"  # a grouped predicate has a matching way to show a frame

    @property
    def where(self) -> str:
        """SQL over e (event) and r (recording), with its values in "params"."""
        return " AND ".join(self.conditions) if not self.nothing else "FALSE"

    def value(self, value: Any) -> str:
        name = f"q{len(self.params)}"
        self.params[name] = value
        return f"%({name})s"

    def add(self, sql: str, *, plain: str | None = None, proven: bool = False) -> None:
        self.conditions.append(sql)
        self.received.append(plain or sql)
        if not proven:
            self.unproven.append(sql)


def _numbers(values: list[int]) -> str:
    return ",".join(str(int(value)) for value in values) or "NULL"


def _between(match: Match, column: str, part: Range) -> str:
    signs = {"low": ">=", "above": ">", "high": "<", "upto": "<="}
    found = {name: getattr(part, name) for name in signs}
    return " AND ".join(
        f"{column}{signs[name]}{match.value(float(edge))}::float8"
        for name, edge in found.items()
        if edge is not None
    )


def _frequency(match: Match, table: str, part: Exactly | Range) -> str:
    """In whole hertz, so that the index on the frequency serves it."""
    column = f"{table}.freq_hz"
    if isinstance(part, Exactly):
        if not part.tolerance:
            return f"{column}={match.value(part.hz)}::bigint"
        low, high = part.hz - part.tolerance, part.hz + part.tolerance + 1
    else:
        low = part.low if part.low is None else math.ceil(part.low)
        low = low if part.above is None else math.floor(part.above) + 1
        high = part.high if part.high is None else math.ceil(part.high)
        high = high if part.upto is None else math.floor(part.upto) + 1
    edges = [f"{column}>={match.value(low)}::bigint"] if low is not None else []
    edges += [f"{column}<{match.value(high)}::bigint"] if high is not None else []
    return f"({' AND '.join(edges)})"


def _variants(value: str | float | bool) -> list[str]:
    """The JSON values that this text can stand for. Decoders write some numbers as text."""
    if isinstance(value, bool):
        return [json.dumps(value)]
    # Written out in full, because 0.00001 would become 1e-05 and then match nothing.
    text = value if isinstance(value, str) else format(Decimal(json.dumps(value)), "f")
    found = [json.dumps(text)]
    number = r"-?(0|[1-9]\d{0,400})(\.\d{1,400})?([eE][+-]?\d{1,3})?"
    if re.fullmatch(number, text) or text in ("true", "false"):
        found.append(text)
    return found


def _correction_path(subject: str) -> list[str]:
    return subject.removeprefix("field.").removeprefix("decoded.").split(".")


def field_paths(name: str) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Match both generations of a decoder field, at each actual storage path."""
    for alias in (name, *fields.ALIASES.get(name, ())):
        paths = [tuple(alias.split("."))]
        # The panel links to dotted keys as well as nested ones. Resolve both only for
        # advertised names, and check visibility for each path as it was actually stored.
        if alias == name and len(paths[0]) > 1 and alias in fields.KNOWN:
            paths.append((alias,))
        for outer in ((), ("decoded",)):
            for one in paths:
                yield alias, (*outer, *one)


def _field(match: Match, part: Field) -> tuple[str, str]:
    """The item's own value, beside the call's own fields or inside "decoded", and a corrected one."""
    path = part.name.split(".")
    values = _variants(part.value)

    def nest(value: str, names: tuple[str, ...]) -> str:
        for name in reversed(names):
            value = f"{{{json.dumps(name)}:{value}}}"
        return value

    # A list matches when it holds the value. An older reader may use another path.
    held = [form for value in values for form in (value, f"[{value}]")]
    own, restricted = [], []
    for name, names in field_paths(part.name):
        target = own if content.shows(names, part.value) else restricted
        tests = [f"e.fields @> {match.value(nest(value, names))}::jsonb" for value in held]
        if part.name == "ps" and name == "station":
            # Other protocols also use station, but it is not an RDS service label there.
            target.append(
                f"(e.protocol_id IN (SELECT id FROM protocol WHERE name='rds') AND ({' OR '.join(tests)}))"
            )
        else:
            target.extend(tests)
    if part.name == "network":
        # Network means a TETRA MCC/MNC pair or a system name on older decoder fields too.
        for value in values:
            for outer in ((), ("decoded",)):
                system = nest(value, (*outer, "system"))
                own.append(f"e.fields @> {match.value(system)}::jsonb")
            mcc, sep, mnc = str(part.value).partition(":")
            if sep and mcc.isdigit() and mnc.isdigit():
                for outer in ((), ("decoded",)):
                    pair = {"mcc": int(mcc), "mnc": int(mnc)}
                    if outer:
                        pair = {outer[0]: pair}
                    own.append(f"e.fields @> {match.value(json.dumps(pair))}::jsonb")
    # The panel links to the call column, not a decoder's status of the same name.
    if part.name == "status" and content.shows(path, part.value, content.COLUMNS):
        status = match.value(str(part.value))
        own.append(
            f"e.kind='call' AND EXISTS(SELECT FROM call c WHERE c.event_id=e.id AND c.status={status})"
        )
    if part.name == "colour":  # the panel takes the colour from the call column
        code = match.value(json.dumps({"code": f"CC {part.value}"}))
        colour = match.value(str(part.value))
        own.append(
            f"""(e.fields @> {code}::jsonb AND ({_CLEAR} OR EXISTS(
                SELECT FROM call c WHERE c.event_id=e.id AND c.colour::text={colour})))"""
        )
    if restricted:
        own.append(f"(({' OR '.join(restricted)}) AND {_CLEAR})")
    if part.name in _SHAPES:
        texts = match.value([json.loads(one) if one[0] == '"' else one for one in values])
        same = f"to_jsonb(h.{part.name})=ANY({match.value(values)}::jsonb[])"
        own.append(
            f"e.kind='signal' AND {_SHAPE.format(f'({same} OR h.{part.name}::text=ANY({texts}))')}"
        )
    names = [part.name, f"field.{part.name}", f"decoded.{part.name}"]
    public = [name for name in names if content.shows(_correction_path(name), part.value)]
    subject = f"d.subject=ANY({match.value(names)})"
    if public != names:
        visible = f"d.subject=ANY({match.value(public)}) OR " if public else ""
        subject += f" AND ({visible}{_CLEAR_EDIT})"
    corrected = _EDITED.format(
        f""" AND d.kind='correction' AND {subject}
        AND d.value=ANY({match.value(values)}::jsonb[])"""
    )
    return f"({' OR '.join(own)})", corrected


def _reading(match: Match, part: Field) -> str:
    """A normalised measurement row of a clear item."""
    if isinstance(part.value, bool) or not isinstance(part.value, int | float):
        try:
            value = float(part.value)
        except TypeError, ValueError:
            match.nothing = True
            return "FALSE"
    else:
        value = float(part.value)
    name = match.value(part.name)
    edge = match.value(value)
    return f"""EXISTS(SELECT FROM measurement m WHERE m.event_id=e.id AND m.name={name}
        AND {_CLEAR} AND m.value{part.op}{edge}::float8)"""


def _whole(text: str) -> str:
    """A pattern for PostgreSQL: this text with no letter or digit beside it."""
    return rf"(^|[^[:alnum:]]){r'\s+'.join(map(re.escape, text.split()))}($|[^[:alnum:]])"


def _mistakes(word: Word, mode: str) -> int:
    """How many wrong letters are allowed.

    A number or a call sign is never fuzzy: one digit more is another radio.
    """
    if mode != "fuzzy" or not word.text.isalpha() or len(word.text) < 4:
        return 0
    return 2 if len(word.text) >= 8 else 1


def _near(one: str, two: str, most: int) -> bool:
    """Whether so few letters differ. Two that changed places count as one, as in the index."""
    if abs(len(one) - len(two)) > most:
        return False
    before: list[int] = []
    last = list(range(len(two) + 1))
    for i, a in enumerate(one, 1):
        row = [i]
        for j, b in enumerate(two, 1):
            best = min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (a != b))
            if i > 1 and j > 1 and a == two[j - 2] and b == one[i - 2]:
                best = min(best, before[j - 2] + 1)
            row.append(best)
        before, last = last, row
    return last[-1] <= most


def _wildcard(word: Word) -> str:
    # Word admits only letters, digits and these two operators. ParadeDB matches
    # the entire indexed token, not an arbitrary substring or regular expression.
    return word.text.lower().replace("*", ".*").replace("?", ".")


def _finder(word: Word, mode: str) -> Callable[[str], bool]:
    """Whether a text of the owner has this word, by the same rules as the word index."""
    if word.wildcard:
        pattern = re.compile(_wildcard(word))
        return lambda text: any(map(pattern.fullmatch, re.findall(r"[^\W_]+", text.lower())))
    if most := _mistakes(word, mode):
        wanted = word.text.lower()
        near = cache(lambda one: _near(one, wanted, most))  # the same words come again and again
        return lambda text: any(map(near, re.findall(r"[^\W_]+", text.lower())))
    # Between plain words any point or dash may stand. One that was typed must be there.
    between = r"[\W_]+" if word.text.replace(" ", "").isalnum() else r"\s+"
    whole = between.join(map(re.escape, word.text.split()))
    exact = re.compile(rf"(?<![^\W_]){whole}(?![^\W_])", re.IGNORECASE)
    return lambda text: bool(exact.search(text))


def _columns(match: Match, word: Word, mode: str) -> dict[str, str]:
    """How each place of a search row is asked for this word."""
    places = [place for place in COLUMNS if word.place in ("", place)]
    if not places:
        return {}
    operator, value = _candidate(word, mode)
    predicate = operator.replace("%s", match.value(value))
    found = {place: f"s.{COLUMNS[place]} {predicate}" for place in places}
    if word.wildcard or word.text.replace(" ", "").isalnum():
        return found
    # The index drops points, slashes and dashes, so EX-10 would also find EX/10.
    exact = match.value(_whole(word.text))
    return {place: f"({sql} AND s.{COLUMNS[place]} ~* {exact})" for place, sql in found.items()}


def _leaves(value: Any, path: list[str] | None = None) -> list[str]:
    """Values as text, limited to what an encrypted item shows when given a path."""
    if path is not None and not content.shows(path, value):
        return []
    if isinstance(value, dict):
        return [text for k, v in value.items() for text in _leaves(v, [*path, k] if path else None)]
    if isinstance(value, list):
        return [text for one in value for text in _leaves(one, path)]
    if value is None:
        return []
    return [str(value).lower() if isinstance(value, bool) else str(value)]


def _candidate(word: Word, mode: str) -> tuple[str, str]:
    if word.wildcard:
        return "@@@ pdb.regex(%s)", _wildcard(word)
    if most := _mistakes(word, mode):
        return f"&&& %s::pdb.fuzzy({most},f,t)", word.text
    return "### %s", word.text


async def _written(conn: AsyncConnection, match: Match) -> None:
    """Only indexed hits need the final checks of punctuation and visible JSON leaves."""
    for term in match.terms:
        word = term.asked
        if not isinstance(word, Word) or word.place not in (
            "",
            "tag",
            "note",
            "correction",
            "name",
        ):
            continue
        operator, value = _candidate(word, match.filter.mode)
        has = _finder(word, match.filter.mode)
        found: dict[str, list[str]] = {}
        corrections: list[tuple[str, str, list[str]]] = []
        if word.place in ("", "tag"):
            tags = await conn.execute(
                f"SELECT id::text,name FROM viewer.tag WHERE name {operator}".encode(), (value,)
            )
            async for tag, name in tags:
                if has(name):
                    found.setdefault("tag", []).append(tag)
        if word.place != "tag":
            kinds = [word.place] if word.place else ["note", "correction", "name"]
            rows = await conn.execute(
                f"""SELECT DISTINCT kind,value::text,subject FROM viewer.edit
                    WHERE kind=ANY(%s) AND search_text {operator}""".encode(),
                (kinds, value),
            )
            async for kind, stored, name in rows:
                # Keep the spelling of numbers: 1.50 and 1.5 are distinct to a reader.
                body = json.loads(stored, parse_float=str, parse_int=str)
                if not any(map(has, _leaves(body))):
                    continue
                if kind == "name":
                    try:
                        who = ids.Identity.parse(name)
                    except Problem:
                        continue
                    term.called.add(str(who))
                    continue
                found.setdefault(kind, []).append(stored)
                if kind == "correction":
                    corrections.append((name, stored, _leaves(body, _correction_path(name))))
        for kind, values in found.items():
            column = "d.subject=ANY({}::text[])" if kind == "tag" else "d.value=ANY({}::jsonb[])"
            condition = column.format(match.value(values))
            if kind == "correction":
                # The same value can occur under two names, or in two different branches.
                shown = [
                    (name, stored) for name, stored, leaves in corrections if any(map(has, leaves))
                ]
                visible = _CLEAR_EDIT
                if shown:
                    names, bodies = map(list, zip(*shown, strict=True))
                    visible += f""" OR (d.subject,d.value::text) IN (SELECT * FROM
                        unnest({match.value(names)}::text[],{match.value(bodies)}::text[]))"""
                condition += f" AND ({visible})"
            term.edits[kind] = _EDITED.format(f" AND d.kind='{kind}' AND {condition}")


def name_aliases(subject: str) -> list[str]:
    """Every channel subject spelling to read, canonical first; other identities stay as written."""
    try:
        who = ids.Identity.parse(subject)
    except Problem:
        return [subject]
    if (
        who.scheme != "channel"
        or not who.network
        or not who.value.isascii()
        or not who.value.isdecimal()
        or len(who.value) > 16
    ):
        return [str(who)]
    return channel_identities([who.network], int(who.value)) or [str(who)]


async def names(conn: AsyncConnection, only: list[str] | None = None) -> dict[str, str]:
    """The owner's exact saved names, optionally limited to the identities on one page.

    Channel names are keyed by the canonical protocol subject, so a row recorded as an
    alias (for example nxdn48) and a name saved under either spelling find each other.
    Scoped fallbacks are applied by name_for and named_subject, never stored here.
    """
    if only == []:
        return {}
    if not await refresh.existing(conn, "viewer.name"):
        return {}
    if only is None:
        rows = await conn.execute("SELECT identity,name FROM viewer.name ORDER BY at,identity")
    else:
        wanted_set: set[str] = set()
        for subject in only:
            for one in name_aliases(subject):
                wanted_set.add(one)
                try:
                    who = ids.Identity.parse(one)
                except Problem:
                    continue
                if who.scheme != "channel" and who.network:
                    wanted_set.add(str(ids.Identity(who.scheme, who.value)))
        wanted = sorted(wanted_set)
        if not wanted:
            return {}
        rows = await conn.execute(
            "SELECT identity,name FROM viewer.name WHERE identity=ANY(%s) ORDER BY at,identity",
            (wanted,),
        )
    found = {}
    async for text, name in rows:
        try:
            ids.Identity.parse(text)
        except Problem:
            continue  # what is stored there is not checked by the database
        # Channel subjects hold the protocol in the network slot, as in channel:<protocol>:<hz>.
        found[name_aliases(text)[0]] = name
    return found


def name_for(named: dict[str, str], scheme: str, value: str, network: str = "") -> str | None:
    """Resolve a saved name scoped-first, falling back to the unscoped identity."""
    if network and (name := named.get(str(ids.Identity(scheme, value, network)))) is not None:
        return name
    return named.get(str(ids.Identity(scheme, value)))


def stored_for(named: dict[str, str], scheme: str, value: str, network: str = "") -> str | None:
    """The exact saved name for this identity, without an unscoped fallback."""
    return named.get(str(ids.Identity(scheme, value, network)))


def subject_name(named: dict[str, str], subject: str) -> str | None:
    """The displayed saved name for a subject, scoped-first with an unscoped fallback."""
    key = name_aliases(subject)[0]
    if key in named:
        return named[key]
    try:
        who = ids.Identity.parse(key)
    except Problem:
        return None
    if who.scheme != "channel" and who.network:
        return named.get(str(ids.Identity(who.scheme, who.value)))
    return None


def named_subject(named: Collection[str], subject: str) -> bool:
    """Whether a subject has a saved name, scoped or by its unscoped fallback."""
    key = name_aliases(subject)[0]
    if key in named:
        return True
    try:
        who = ids.Identity.parse(key)
    except Problem:
        return False
    return (
        who.scheme != "channel"
        and bool(who.network)
        and str(ids.Identity(who.scheme, who.value)) in named
    )


def protocol_alias(protocol: str | None) -> str | None:
    """The canonical protocol spelling for a recorded alias, or the name itself."""
    if not protocol:
        return protocol
    aliases = _PROTOCOL_ALIASES.get(protocol)
    return aliases[0] if aliases else protocol


def protocol_aliases(protocol: str | None) -> tuple[str, ...]:
    """Canonical spelling first, then the other recorded names for the same system."""
    if not protocol:
        return ()
    return _PROTOCOL_ALIASES.get(protocol, (protocol,))


def channel_identity(protocol: str | None, hz: int | None) -> str | None:
    """The canonical name subject of a channel tuning: scheme channel, protocol in the network slot."""
    canonical = protocol_alias(protocol)
    if not canonical or hz is None:
        return None
    return str(ids.Identity("channel", str(int(hz)), canonical))


def channel_identities(protocols: Iterable[str | None], hz: int | None) -> list[str]:
    """Every protocol spelling that can name this tuning, canonical first."""
    if hz is None:
        return []
    found: list[str] = []
    for protocol in protocols:
        for spelling in protocol_aliases(protocol):
            one = str(ids.Identity("channel", str(int(hz)), spelling))
            if one not in found:
                found.append(one)
    return found


async def open_suggestions(
    conn: AsyncConnection,
    subjects: list[str],
    named: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """The highest-priority open name suggestion for each subject that has one.

    A saved name closes suggestions for every spelling of the same channel tuning.
    """
    if not subjects or not await refresh.existing(conn, "viewer.open_candidate"):
        return {}
    saved = named if named is not None else await names(conn, subjects)
    # Only a genuinely saved unscoped name closes its fallback for other networks. A scoped
    # name closes just that scope, leaving independently scoped suggestions for other networks.
    closed = {name_aliases(key)[0] for key in saved}
    wanted = list(subjects)
    for subject in subjects:
        try:
            who = ids.Identity.parse(subject)
        except Problem:
            continue
        if who.scheme != "channel" and who.network:
            plain = str(ids.Identity(who.scheme, who.value))
            if plain not in wanted:
                wanted.append(plain)
    rows = await conn.execute(
        """SELECT DISTINCT ON (subject) subject,id::text,proposal FROM viewer.open_candidate
            WHERE subject=ANY(%s) ORDER BY subject,priority""",
        (wanted,),
    )
    found: dict[str, dict[str, Any]] = {}
    async for subject, ident, proposal in rows:
        if named_subject(closed, subject):
            continue
        name = proposal.get("name") if isinstance(proposal, dict) else None
        context = not isinstance(proposal, dict) or bool(proposal.get("context_only"))
        found[subject] = {
            "id": ident,
            "subject": subject,
            "label": name,
            "confidence": "context" if context or not name else "name",
        }
    return found


async def named_or_suggested(
    conn: AsyncConnection,
    channels: list[list[str]],
    talkgroups: list[str | None] | None = None,
) -> list[tuple[str | None, dict[str, Any] | None]]:
    """For each row, its saved channel name and its top open name suggestion.

    A saved channel name wins over other protocol spellings of the same tuning and closes
    their suggestions. An open suggestion is taken from the channel subjects first, then the
    active talkgroup.
    """
    talkgroups = talkgroups or [None] * len(channels)
    wanted = sorted(
        {one for group in channels for one in group} | {one for one in talkgroups if one}
    )
    if not wanted:
        return [(None, None) for _ in channels]
    named = await names(conn, wanted)
    suggested = await open_suggestions(conn, wanted, named)
    found = []
    for group, talkgroup in zip(channels, talkgroups, strict=True):
        channel_name = next((named[one] for one in group if one in named), None)
        fallback = None
        if talkgroup:
            try:
                who = ids.Identity.parse(talkgroup)
                if (
                    who.scheme != "channel"
                    and who.network
                    and subject_name(named, talkgroup) is None
                ):
                    fallback = str(ids.Identity(who.scheme, who.value))
            except Problem:
                fallback = None
        suggestion = next(
            (suggested[one] for one in (*group, talkgroup, fallback) if one and one in suggested),
            None,
        )
        found.append((channel_name, suggestion))
    return found


async def _people(conn: AsyncConnection, terms: list[Term]) -> None:
    """Find every identity that a term means. Equal numbers on two systems are two identities."""
    values: set[str] = set()
    for term in terms:
        match term.asked:
            case Who(id=full, value=value):
                values.add((ids.Identity.parse(full).value if full else value).lower())
            case Word(text=text, place=""):
                values.add(text.lower())
    called = [ids.Identity.parse(who) for term in terms for who in term.called]
    if not values and not called:
        return
    rows = await conn.execute(
        """SELECT p.id,coalesce(u.id,i.id),p.scheme,p.value,p.network FROM party p
        LEFT JOIN viewer_derived.identity i ON i.scheme=p.scheme AND i.value=p.value
            AND i.network=p.network
        LEFT JOIN viewer_derived.identity u ON u.scheme=p.scheme AND u.value=p.value
            AND u.network=''
        WHERE lower(p.value)=ANY(%s) OR (p.scheme,p.value) IN
            (SELECT * FROM unnest(%s::text[],%s::text[]))
        ORDER BY p.scheme,p.value,p.network""",
        (list(values), [one.scheme for one in called], [one.value for one in called]),
    )
    people = await rows.fetchall()
    wanted = sorted({str(ids.Identity(row[2], row[3], row[4])) for row in people})
    named = await names(conn, wanted)
    found = [
        Person(
            row[0],
            row[1],
            row[2],
            row[3],
            name_for(named, row[2], row[3], row[4]),
            row[4],
            stored_for(named, row[2], row[3], row[4]),
        )
        for row in people
    ]
    for term in terms:
        match term.asked:
            case Who(id=full) if full:
                who = ids.Identity.parse(full)
                term.people = (
                    [one for one in found if one.id == str(who)]
                    if who.network
                    else [
                        one for one in found if one.scheme == who.scheme and one.value == who.value
                    ]
                )
            case Who(value=value):
                term.people = [one for one in found if one.value.lower() == value.lower()]
            case Word(text=text, place=place):
                same = "" if place else text.lower()
                term.people = [
                    one
                    for one in found
                    if one.value.lower() == same
                    or one.id in term.called
                    or (
                        one.stored is None
                        and str(ids.Identity(one.scheme, one.value)) in term.called
                    )
                ]


async def _needs_a_time(conn: AsyncConnection, given: Filter) -> None:
    """Weak items are nearly all items and have no index, so a search for them needs a time."""
    strength = given.snr_db
    if not strength or given.start or (strength.bottom or -math.inf) >= STRONG_DB:
        return
    problem = Problem(
        "need_time",
        f"A strength below {STRONG_DB} dB needs a time range. Say when to start, or ask for {STRONG_DB} dB or more.",
    )
    row = await (await conn.execute("SELECT max(t) FROM event")).fetchone()
    if row and row[0]:
        end = row[0] + timedelta(seconds=1)
        suggested: dict[str, Any] = {"from": stamp(end - timedelta(days=1)), "to": stamp(end)}
        detail: dict[str, Any] = {"suggest": suggested}
        problem.body["error"] |= detail
    raise problem


async def _named(
    conn: AsyncConnection, match: Match, query: str, asked: tuple[str, ...], what: str
) -> list[tuple[Any, ...]]:
    """What is stored under these names, each with its name in small letters first. A name that is not there fits no item, and is noted."""
    rows = await (await conn.execute(query.encode(), (list(asked),))).fetchall()
    known = {row[0] for row in rows}
    match.notes += [
        f"There is no {what} called {name} here." for name in asked if name.lower() not in known
    ]
    return rows


def _call_visibility(match: Match) -> None:
    """Use the measured audio peak, never the radio level or the absence of speech.

    A message belongs to the call by recording, channel, time and compatible slot.
    Test its check alone: neither text nor access to the payload is required.
    """
    visibility = match.filter.call_visibility
    if not visibility:
        return
    match.add("e.kind='call'")
    if visibility == "all":
        return
    cutoff = f"AND note.id<={match.value(match.marker)}" if match.marker is not None else ""
    hidden = f"""EXISTS(SELECT FROM call c WHERE c.event_id=e.id AND NOT {content.ENCRYPTED}
        AND (coalesce(c.audio_seconds,e.seconds)<0.7::real OR
            (jsonb_typeof(e.fields->'audio_peak_dbfs')='number'
             AND e.fields->'audio_peak_dbfs' < '-50'::jsonb))
        AND NOT EXISTS(SELECT FROM event note WHERE note.kind='message' AND note.checked='passed'
            AND note.recording_id=e.recording_id AND note.freq_hz=e.freq_hz {cutoff}
            AND note.t BETWEEN e.t AND e.t+coalesce(c.audio_seconds,e.seconds,0)*interval '1 second'
            AND (c.slot IS NULL OR coalesce(note.fields->>'slot',note.fields->'decoded'->>'slot',
                c.slot::text)=c.slot::text)))"""
    match.add(hidden if visibility == "hidden" else f"NOT {hidden}")


async def transcript(conn: AsyncConnection, match: Match, *, predicate: bool = False) -> str:
    """State or a test for words, over e and c. No text goes into the reply.

    The first finished reading creates a document. More models update it in place.
    Check the words, not the joined heading, unless this is an older, joined-only load.
    """
    match.params.update(content.SHORT_PARAMS)
    edge = ""
    if match.document is not None:
        limit = match.value(match.document)
        edge = f"""AND d.id<={limit} AND NOT EXISTS(SELECT FROM first_words f
            WHERE f.document_id=d.id AND f.arrival>{limit})"""
    words = "d.text ~ '[[:alnum:]]'"
    states = ""
    if await refresh.existing(conn, "radio.transcript"):
        words = f"""coalesce((SELECT bool_or(h.text ~ '[[:alnum:]]') FROM transcript h
            WHERE h.event_key=e.event_key AND h.state='done'),{words})"""
        states = """WHEN EXISTS(SELECT FROM transcript h WHERE h.event_key=e.event_key
                    AND h.state IN ('no speech','done')) THEN 'no_speech'
            WHEN EXISTS(SELECT FROM transcript h WHERE h.event_key=e.event_key
                    AND h.state='failed') THEN 'failed'"""
    forbidden = f"({content.ENCRYPTED} OR ({content.SHORT_CALL}) IS TRUE)"
    done = f"""EXISTS(SELECT FROM document d WHERE d.event_id=e.id AND d.part='transcript'
            {edge} AND {words})"""
    if predicate:
        return f"NOT {forbidden} AND {done}"
    return f"""CASE WHEN {forbidden} THEN 'not_allowed'
        WHEN {done} THEN 'done'
        {states}
        WHEN c.mp3 IS NULL OR c.status='failed' THEN 'not_allowed' ELSE 'waiting' END"""


async def compile(
    conn: AsyncConnection,
    given: Filter,
    marker: int | None = None,
    *,
    hidden: bool = False,
    document: int | None = None,
    now: datetime | None = None,
) -> Match:
    """Build the common predicate, optionally at a previously pinned load and clock."""
    from airsweeper.viewer.query import language

    return await language.compile(
        conn, given, marker, hidden=hidden, document=document, now=now, base=_compile_flat
    )


async def _compile_flat(
    conn: AsyncConnection,
    given: Filter,
    marker: int | None = None,
    *,
    hidden: bool = False,
    document: int | None = None,
) -> Match:
    """Compile one conjunction and record any safe shortcuts for its required predicates."""
    await _needs_a_time(conn, given)
    match = Match(given, marker, document=document)
    if marker is not None:
        edge = match.value(marker)
        match.add(f"e.id<={edge}")
        match.hints.append(f"s.event<={edge}")
    for column, own, values in (
        ("e.t>=", "s.t>=", given.start),
        ("e.t<", "s.t<", given.end),
    ):
        if values:
            moment = match.value(values)
            match.add(f"{column}{moment}")
            match.hints.append(f"{own}{moment}")
    if given.frequencies:
        match.add(f"({' OR '.join(_frequency(match, 'e', one) for one in given.frequencies)})")
        match.hints.append(
            f"({' OR '.join(_frequency(match, 's', one) for one in given.frequencies)})"
        )
    if given.types:
        query = """SELECT lower(name),id,name FROM protocol
            WHERE lower(name)=ANY(SELECT lower(unnest(%s::text[])))"""
        found = await _named(conn, match, query, given.types, "type")
        match.nothing |= not found
        match.add(f"e.protocol_id IN ({_numbers([number for _, number, _ in found])})")
        # The word index compares capitals too, so it needs the names as they are stored.
        match.hints.append(f"s.protocol=ANY({match.value([name for _, _, name in found])})")
    if given.checks:
        checks = ",".join(f"'{one}'" for one in given.checks)  # from a fixed list
        match.add(f"e.checked IN ({checks})")
        match.hints.append(f"s.checked IN ({checks})")
    if given.checked_clear:
        match.add(f"e.checked='passed' AND {_CLEAR}")
    if given.encrypted is not None:
        # Read the current item even when the search row predates its latest state.
        match.add(f"NOT {_CLEAR}" if given.encrypted else _CLEAR)
    if given.protections:
        tiers = ",".join(f"'{one}'" for one in given.protections)  # from a fixed list
        match.add(f"({content.PROTECTION}) IN ({tiers})")
    if given.receivers:
        match.add(f"r.radio=ANY({match.value(list(given.receivers))})")
    if given.recordings:
        chosen = match.value(list(given.recordings))
        match.add(f"r.uid=ANY({chosen}::uuid[])")
    if given.decoders:
        chosen = match.value(list(given.decoders))
        match.add(
            f"""e.decoder_id IN (SELECT id FROM decoder
            WHERE name=ANY({chosen}) OR name||'/'||version=ANY({chosen}))"""
        )
    if given.frame_types:
        match.add(f"e.frame_type=ANY({match.value(list(given.frame_types))})")
    for name, column in (
        ("snr_db", "snr_db"),
        ("level_db", "level_db"),
        ("width_hz", "bandwidth_hz"),
        ("seconds", "seconds"),
    ):
        if part := getattr(given, name):
            match.add(_between(match, f"e.{column}", part))
    if (part := given.snr_db) and (part.bottom or -math.inf) >= STRONG_DB:
        match.add(f"e.snr_db>={STRONG_DB}")  # the condition of the index, word for word
    if given.modulations:
        match.add(_SHAPE.format(f"h.modulation=ANY({match.value(list(given.modulations))})"))
    if given.signal_groups:
        chosen = match.value(list(given.signal_groups))
        match.add(
            _SHAPE.format(f"h.group_id IN (SELECT id FROM signal_group WHERE label=ANY({chosen}))")
        )
    for part in given.fields:
        own, corrected = _field(match, part)
        match.corrected.append(corrected)
        match.add(f"({own} OR {_ITEM.format(corrected)})", plain=own)
    for part in given.readings:
        match.add(_reading(match, part))
    _call_visibility(match)
    if given.historical:
        match.add(
            "EXISTS(SELECT FROM call c WHERE c.event_id=e.id AND c.historical_reason IS NOT NULL)"
        )
    await _edits(conn, match)
    await _terms(conn, match)
    if given.exclude_types:
        chosen = match.value(list(given.exclude_types))
        match.add(f"""NOT EXISTS(SELECT FROM protocol p WHERE p.id=e.protocol_id
            AND lower(p.name)=ANY(SELECT lower(unnest({chosen}::text[]))))""")
    if given.exclude_tags:
        tags = match.value(list(given.exclude_tags))
        omit = _EDITED.format(f""" AND d.kind='tag' AND d.subject IN (SELECT id::text FROM viewer.tag
            WHERE lower(name)=ANY(SELECT lower(unnest({tags}::text[]))))""")
        match.add("NOT " + _ITEM.format(omit))
    if given.exclude_words:
        # Each negative term vetoes a row. Its positive candidate hints would
        # discard precisely the rows we want, so keep them out of the walker.
        veto = Match(
            Filter(words=given.exclude_words, mode=given.mode), marker, params=match.params
        )
        await _terms(conn, veto)
        for condition in veto.conditions:
            match.add(f"NOT ({condition})")
    await _kinds(conn, match, hidden=hidden)
    if "transcript" in given.has:
        done = await transcript(conn, match, predicate=True)
        match.add(f"e.kind='call' AND EXISTS(SELECT FROM call c WHERE c.event_id=e.id AND {done})")
        match.hints.append("s.kind='call'")
    if "audio" in given.has or "transcript" in given.has:
        match.nothing |= match.kinds is not None and "call" not in match.kinds
        match.kinds = ("call",)
    return match


def _position(match: Match) -> str:
    def within(lat: float, lon: float, metres: float) -> str:
        centre = f"ST_SetSRID(ST_MakePoint({match.value(lon)},{match.value(lat)}),4326)::geography"
        return f"ST_DWithin(o.geog,{centre},{match.value(metres)})"

    parts = []
    if match.filter.near:
        lat, lon, km = match.filter.near
        parts.append(within(lat, lon, km * 1000))
    if match.filter.bbox:
        west, south, east, north = match.filter.bbox
        # A conservative GiST search circle, followed by exact parallels and
        # meridians. Geography polygons alone bend the north and south edges.
        width = east - west if east > west else 360 + east - west
        centre = (west + width / 2 + 180) % 360 - 180
        parts.append(within((south + north) / 2, centre, (north - south + width) * 56000))
        parts.append(
            f"ST_Y(o.geog::geometry) BETWEEN {match.value(south)} AND {match.value(north)}"
        )
        join = "AND" if west < east else "OR"
        parts.append(
            f"(ST_X(o.geog::geometry)>={match.value(west)} {join} ST_X(o.geog::geometry)<={match.value(east)})"
        )
    return " AND ".join(parts) or "TRUE"


async def _edits(conn: AsyncConnection, match: Match) -> None:
    given = match.filter
    if "audio" in given.has:
        match.add("EXISTS(SELECT FROM call c WHERE c.event_id=e.id AND c.mp3 IS NOT NULL)")
    if "raw" in given.has:
        match.add(f"{_CLEAR} AND e.raw IS NOT NULL")
    if "readings" in given.has:
        match.add(f"{_CLEAR} AND EXISTS(SELECT FROM measurement m WHERE m.event_id=e.id)")
    if "position" in given.has or given.near or given.bbox:
        match.position = _position(match)
        match.add(f"""e.checked='passed' AND EXISTS(SELECT FROM radio.position o
            LEFT JOIN radio.call c ON c.event_id=o.event_id
            WHERE o.event_id=e.id AND NOT {content.ENCRYPTED} AND {match.position})""")
    for name in given.tags:
        query = "SELECT lower(name),id::text FROM viewer.tag WHERE lower(name)=ANY(SELECT lower(unnest(%s::text[])))"
        numbers = [row[1] for row in await _named(conn, match, query, (name,), "tag")]
        match.nothing |= not numbers
        match.edits.append(
            _EDITED.format(f" AND d.kind='tag' AND d.subject=ANY({match.value(numbers)})")
        )
    for kind in given.has:
        if kind not in ("audio", "position", "transcript", "raw", "readings"):
            match.edits.append(_EDITED.format(f" AND d.kind='{kind}'"))
    if match.edits:
        match.add(_ITEM.format(" AND ".join(match.edits)))


async def _terms(conn: AsyncConnection, match: Match) -> None:
    given = match.filter
    match.terms = [Term(one, []) for one in (*given.identities, *given.words)]
    await _written(conn, match)
    await _people(conn, match.terms)
    role = f" AND x.role=ANY({match.value(list(given.roles))})" if given.roles else ""
    for term in match.terms:
        named = _numbers([one.party for one in term.people])
        numbers = [one.number for one in term.people if one.number is not None]
        # The word index refuses an empty set, and an identity gets its number from the worker.
        in_row = (
            f"s.who @@@ pdb.term_set(ARRAY[{_numbers(numbers)}]::bigint[])" if numbers else "FALSE"
        )
        if isinstance(term.asked, Who):
            if not term.people:
                match.nothing = True
                name = term.asked.value or ids.Identity.parse(term.asked.id).value
                match.notes.append(f"There is no identity {name} here.")
            match.add(_PARTY.format(named, role))
            match.hints.append(in_row)
            continue
        term.columns = _columns(match, term.asked, given.mode)
        ways = [_PARTY.format(named, "")] if term.people else []
        if term.columns:
            ways.append(_ROW.format(" OR ".join(term.live_columns.values())))
        ways += [_ITEM.format(sql) for sql in term.edits.values()]
        match.nothing |= not ways
        match.touched += term.edits.values()
        condition = f"({' OR '.join(ways) or 'FALSE'})"
        proven = bool(term.columns and not term.people)
        match.add(condition, proven=proven)
        # Rank by positive terms, favouring a hit in the actual message or transcript.
        spoken = [sql for place, sql in term.live_columns.items() if place in ("text", "said")]
        public = [term.columns[place] for place in ("type",) if place in term.columns]
        safe = [f"({_CLEAR} AND {condition})", *[_ITEM.format(sql) for sql in term.edits.values()]]
        if public:
            safe.append(_ROW.format(" OR ".join(public)))
        if term.people:
            safe.append(_PARTY.format(named, ""))
        boost = f"WHEN {_CLEAR} AND {_ROW.format(' OR '.join(spoken))} THEN 2 " if spoken else ""
        match.ranks[term.asked] = [f"CASE {boost}WHEN {' OR '.join(safe)} THEN 1 ELSE 0 END"]
        # The fast walker trusts an index hit unless the live event can
        # contradict its text. Recheck just this term, not the whole result.
        if proven:
            guards = []
            if "text" in term.columns or "said" in term.columns:
                guards.append("NOT e.encrypted")
            if "place" in term.columns:
                guards.append(f"(e.kind<>'frame' OR NOT {search_items.FRAME_PLACE_HIDDEN})")
            if guards:
                match.unproven.append(f"(({' AND '.join(guards)}) OR {condition})")
        hints = [term.words] if term.columns else []
        hints += [in_row] if term.people else []
        match.hints.append(f"({' OR '.join(hints) or 'FALSE'})")


async def _kinds(conn: AsyncConnection, match: Match, *, hidden: bool) -> None:
    given = match.filter
    edited = _ITEM.format(_EDITED.format(""))
    special = bool(match.terms or match.edits)
    labelled = (
        search_items.LABELLED_FRAME if any("place" in term.columns for term in match.terms) else ""
    )
    if given.message_group:
        # This scope explicitly selects its frames, so it leaves no routine frames hidden.
        kinds, protocols, condition = MESSAGE_GROUPS[given.message_group]
        match.kinds = tuple(kind for kind in kinds if not given.kinds or kind in given.kinds)
        match.nothing |= hidden or not match.kinds
        if protocols:
            # As for a type filter, give the planner the actual numbers. A join on
            # names can walk hours of unrelated frames backwards in time order.
            rows = await conn.execute(
                "SELECT id FROM protocol WHERE name=ANY(%s)", (list(protocols),)
            )
            numbers = [number async for (number,) in rows]
            match.nothing |= not numbers
            match.add(f"e.protocol_id IN ({_numbers(numbers)})")
        match.add(condition)
        if given.kinds:
            chosen = ",".join(f"'{one}'" for one in given.kinds)  # from a fixed list
            match.add(f"e.kind IN ({chosen})")
    elif hidden:
        # Whatever asks for an edit already shows the frames that have one.
        match.nothing |= bool(given.kinds or given.routine or match.edits or match.position)
        match.nothing |= any(not term.people for term in match.terms)
        match.kinds = ("frame",)
        match.add("e.kind='frame'" + (f" AND NOT {edited}" if special else ""))
        if labelled:
            match.add(f"NOT {labelled}")
    elif given.kinds:
        match.kinds = given.kinds
        chosen = ",".join(f"'{one}'" for one in given.kinds)  # from a fixed list
        match.add(f"e.kind IN ({chosen})")
        match.hints.append(f"s.kind IN ({chosen})")
    elif not given.routine and not match.position:
        match.kinds = ("call", "message", "signal")
        if labelled:
            match.kinds += ("frame",)
            match.add(f"(e.kind<>'frame' OR {edited} OR {labelled})")
        else:
            match.add(f"(e.kind<>'frame' OR {edited})" if special else "e.kind<>'frame'")
        if match.terms and all(term.people for term in match.terms):
            # Its identities are enough, and the worker may not have made its search row yet.
            match.touched.append(
                f"""(v.kind='frame' AND {_EDITED.format("")} AND (SELECT s.event
                    FROM viewer_derived.search_item s WHERE s.recording=v.recording
                    AND s.uid=left(v.key,32)::uuid) IS DISTINCT FROM v.event)"""
            )
