"""Pages, counts, identities and frozen lists for a filter. Rows and counts are separate requests."""

from __future__ import annotations

import hmac
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.rows import dict_row

from airsweeper.listen_metadata import unconfirmed_sensor
from airsweeper.viewer import content, files, paging, refresh
from airsweeper.viewer.edits import bulk, store
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.ids import Identity
from airsweeper.viewer.paging import COUNTED, stamp
from airsweeper.viewer.query import language, ordered, tunings
from airsweeper.viewer.query import match as matching
from airsweeper.viewer.query.filter import Field, Filter, Word
from airsweeper.viewer.query.match import Match, Person
from airsweeper.viewer.query.walk import FIRST, Clock, Place, candidates, walk
from airsweeper.viewer.refresh import search_items, summaries

SECONDS = 0.8  # for the search itself, so that a reply takes less than one second
_HOUR = timedelta(hours=1)
_SNIPPET = 300


@dataclass(frozen=True, slots=True)
class _Token:
    """Where a list or a count goes on. It only fits the filter that it was made for."""

    marker: int
    place: Place
    stretch: timedelta = FIRST
    counted: int = 0
    document: int | None = None
    anchor: datetime | None = None

    def seal(self, purpose: str, given: Filter) -> str:
        place = paging._seal(
            paging._Place(self.marker, *self.place, document=self.document, anchor=self.anchor)
        )
        text = f"{place}.{round(self.stretch.total_seconds())}.{self.counted}"
        return f"{text}.{_sign(purpose, given, text)}"

    @classmethod
    def open(cls, text: str, purpose: str, given: Filter) -> _Token:
        found = re.fullmatch(r"([\w-]+)\.(\d{1,12})\.(\d{1,12})\.([0-9a-f]{32})", text, re.ASCII)
        if not found:
            raise Problem(
                "list_expired", "This list has expired. Load it again from the start.", 410
            )
        place = paging._open(found[1])
        if not hmac.compare_digest(found[4], _sign(purpose, given, text.rpartition(".")[0])):
            raise Problem("other_search", "This place belongs to another search. Start again.", 409)
        seconds = timedelta(seconds=max(1, int(found[2])))
        return cls(
            place.marker,
            Place(place.t, place.uid, place.recording),
            seconds,
            int(found[3]),
            place.document,
            place.anchor,
        )


def _sign(purpose: str, given: Filter, text: str) -> str:
    # Legacy filters keep their original signature, including across upgrades.
    scope = json.dumps(given.json(), sort_keys=True) if language.extended(given) else repr(given)
    whole = f"{purpose}\0{text}\0{scope}".encode()
    return hmac.digest(paging._KEY.get(), whole, "sha256").hex()[:32]


async def _value(conn: AsyncConnection, query: str, values: Any = ()) -> Any:
    row = await (await conn.execute(query.encode(), values)).fetchone()
    return row[0] if row else None


async def _dicts(conn: AsyncConnection, query: str, values: Any) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(query.encode(), values, prepare=False)
        return await cursor.fetchall()


async def _behind(conn: AsyncConnection, name: str) -> tuple[bool, dict[str, Any]]:
    """Whether a summary has not read all that is loaded, and what a reply says about its age."""
    state = await refresh.status(conn, name)
    now = await _value(conn, "SELECT now()")
    return state["refreshed"] != stamp(now), state


async def _age(conn: AsyncConnection, match: Match) -> tuple[bool, dict[str, Any]]:
    if match.terms or any(part.words or part.exclude_words for part in match.filter.nodes()):
        return await _behind(conn, search_items.STEP)
    return False, await refresh.status(conn)


def _reference_time() -> datetime:
    return datetime.now(UTC)


def _transcripts(given: Filter) -> bool:
    return any(
        "transcript" in part.has or "done" in part.transcript_states for part in given.nodes()
    )


async def _edge(
    conn: AsyncConnection, given: Filter, token: _Token | None, listed: str | None = None
) -> paging._Place:
    """Keep both high water marks in the cursor. Both writers hold the loader lock."""
    if token:
        return paging._Place(token.marker, document=token.document, anchor=token.anchor)
    if listed is not None:
        return paging._open(listed)
    nodes = tuple(given.nodes())
    anchor = _reference_time() if any(part.relative for part in nodes) else None
    marker = (
        await _value(conn, "SELECT coalesce(max(event_id),0) FROM call")
        if "transcript" in given.has
        else await paging.last_id(conn)
    )
    document = None
    if any(
        "transcript" in (*part.has, *part.exclude_has) or part.transcript_states for part in nodes
    ):
        document = await _value(
            conn,
            """SELECT greatest(0,(SELECT max(id) FROM document),
                (SELECT max(arrival) FROM first_words))""",
        )
    return paging._Place(marker, document=document, anchor=anchor)


async def page(
    conn: AsyncConnection,
    given: Filter,
    after: str | None = None,
    limit: int = 50,
    seconds: float = SECONDS,
    *,
    sort: str = "newest",
    project: Callable[[AsyncConnection, Match, list[int]], Awaitable[list[dict[str, Any]]]]
    | None = None,
) -> dict[str, Any]:
    """Matching items, newest first by default. Screens can project their own fields.

    "after" is null when everything was looked at. Otherwise the list goes on there, also when
    this page is short or empty because the time was up. "searched_back_to" says how far it got.
    """
    clock = Clock(seconds)
    await conn.execute("SET LOCAL jit=off")
    if sort == "-t":  # saved addresses from before the sort control
        sort = "newest"
    if sort not in ("newest", *ordered.ORDERS):
        raise Problem(
            "bad_sort", "Choose a search order: " + ", ".join(("newest", *ordered.ORDERS)) + "."
        )
    if sort == "relevance" and not any(part.words for part in given.nodes()):
        raise Problem("bad_sort", "Relevance needs at least one word or phrase to search for.")
    purpose = "page" if sort == "newest" else f"page:{sort}"
    start, delimiter, progress = (after or "").partition("!")
    token = _Token.open(start, purpose + delimiter + progress, given) if after else None
    check = 0
    edge = await _edge(conn, given, token)
    match = await matching.compile(
        conn, given, edge.marker, document=edge.document, now=edge.anchor
    )
    if sort == "newest":
        found = await walk(
            conn,
            match,
            token.place if token else None,
            limit + 1,
            clock,
            token.stretch if token else FIRST,
            transmissions=project is None,
        )
    else:
        found, check, progress = await ordered.page(
            conn,
            match,
            sort,
            token.place if token else None,
            token.counted if token else 0,
            progress,
            limit,
            clock,
        )
    rows, place = found.rows, found.place
    if len(rows) > limit:
        rows = rows[:limit]
        place = rows[-1].place
    suffix = f"!{progress}" if progress else ""
    following = (
        _Token(
            edge.marker, place, found.stretch, check, document=edge.document, anchor=edge.anchor
        ).seal(purpose + suffix, given)
        + suffix
        if place
        else None
    )
    behind, state = await _age(conn, match)
    # Later loads are outside the marker of this list and cannot make its count stale.
    if not after and project is None and not behind:
        behind, state = await _behind(conn, "tunings")
    empty, last = None, None
    if not rows and not after and not place:
        empty, last = await _empty(conn, match, behind)
    return {
        "items": await (project or _items)(conn, match, [row.event for row in rows]),
        "after": following,
        "marker": paging._seal(edge),
        "complete": place is None,
        "searched_back_to": stamp(place.t)
        if place and (sort == "newest" or (sort == "oldest" and not progress))
        else None,
        "empty": empty,
        "captured": empty != "no_capture",
        "last_recorded": last,
        "notes": match.notes,
        "indexing": behind,
        **state,
    }


async def _empty(conn: AsyncConnection, match: Match, behind: bool) -> tuple[str, str | None]:
    """Only a pending word index in the requested capture can hide a match."""
    given = match.filter
    waiting = "false"
    if behind and (match.terms or any(part.words for part in given.nodes())) and not match.nothing:
        waiting = f"""r.uid IN (SELECT s.recording FROM ({await refresh._stamps(conn)}) s
            LEFT JOIN viewer_derived.loaded l ON l.recording=s.recording AND l.step='search'
            WHERE l.stamp IS DISTINCT FROM s.stamp)"""
    [row] = await _dicts(
        conn,
        f"""SELECT max(r.start) AS last, bool_or(during) AS captured, bool_or(during AND {waiting}) AS pending
        FROM recording r CROSS JOIN LATERAL (SELECT
            (%(end)s::timestamptz IS NULL OR r.start<%(end)s)
            AND (%(start)s::timestamptz IS NULL OR r.start>=%(start)s
                OR r.start+r.seconds*interval '1 second'>%(start)s) AS during) span
        WHERE (%(receivers)s::text[]='{{}}' OR r.radio=ANY(%(receivers)s))
            AND (%(recordings)s::uuid[]='{{}}' OR r.uid=ANY(%(recordings)s))""",
        {
            "start": given.start,
            "end": given.end,
            "receivers": list(given.receivers),
            "recordings": list(given.recordings),
        },
    )
    if not row["captured"]:
        return "no_capture", stamp(row["last"]) if row["last"] else None
    return ("indexing" if row["pending"] else "no_matches"), None


def _asked(term: matching.Term) -> str:
    return term.asked.text if isinstance(term.asked, Word) else term.asked.id or term.asked.value


async def _items(
    conn: AsyncConnection, match: Match, events: list[int], *, previews: bool = True
) -> list[dict[str, Any]]:
    """The rows of a page. "matched" says for each part of the search where it was found."""
    if not events:
        return []
    marks = [
        f"CASE WHEN {sql} THEN '{place}' END"
        for term in match.terms
        for place, sql in term.marks.items()
    ]
    corrected = [
        f"EXISTS(SELECT FROM viewer.item v WHERE v.recording=r.uid AND v.key=e.event_key AND {sql})"
        for sql in match.corrected
    ]
    transcript, text, index = "NULL", "NULL", ""
    if previews:
        transcript = f"CASE WHEN e.kind='call' THEN {await matching.transcript(conn, match)} END"
        text = f"""CASE WHEN e.kind='call' AND {content.SHORT_CALL} AND s.heard IS NOT NULL
            THEN %(_short_warning)s ELSE coalesce(s.text,s.transcript) END"""
        index = """LEFT JOIN viewer_derived.search_item s ON s.recording=r.uid AND s.uid=e.uid
            AND s.event=e.id AND s.t=e.t"""
    rows = await _dicts(
        conn,
        f"""SELECT e.event_key AS key,r.uid AS recording,e.t,e.kind::text AS kind,
            coalesce(p.name,'') AS type,p.title,e.freq_hz,{ordered.LENGTH} AS seconds,
            e.snr_db,e.checked::text AS checked,
            {content.ENCRYPTED} AS encrypted,{content.PROTECTION} AS protection,
            {content.HEADER_ONLY} AS header_only,{content.KEY_SOURCE} AS key_source,
            e.frame_type,r.radio AS receiver,
            CASE WHEN {content.ENCRYPTED} THEN NULL ELSE encode(sha256(e.raw),'hex') END AS raw_hash,
            {transcript} AS transcript,{text} AS text,
            r.path,c.mp3,e.fields,
            ARRAY(SELECT DISTINCT g.name FROM viewer.item_tag g
                WHERE g.key=e.event_key AND g.recording=r.uid ORDER BY 1) AS tags,
            ARRAY[{",".join(marks) or "NULL"}]::text[] AS marks,
            ARRAY[{",".join(corrected) or "NULL"}]::boolean[] AS corrected,
            (SELECT jsonb_agg(jsonb_build_object('party',x.party_id,'role',x.role,'scheme',q.scheme,
                'value',q.value,'network',q.network) ORDER BY x.role,q.scheme,q.value,q.network)
                FROM event_party x JOIN party q ON q.id=x.party_id
                WHERE x.event_id=e.id) AS who
        FROM event e JOIN recording r ON r.id=e.recording_id LEFT JOIN protocol p ON p.id=e.protocol_id
        LEFT JOIN call c ON c.event_id=e.id
        {index}
        WHERE {"e.kind='call' AND" if match.kinds == ("call",) else ""}
            e.id=ANY(%(_events)s) ORDER BY array_position(%(_events)s::bigint[],e.id)""",
        match.params
        | content.SHORT_PARAMS
        | {"_events": events, "_short_warning": content.SHORT_WARNING},
    )
    named = await matching.names(
        conn,
        [
            str(Identity(one["scheme"], one["value"], one.get("network", "")))
            for row in rows
            for one in row["who"] or []
        ],
    )
    channels = [matching.channel_identities([row["type"]], row["freq_hz"]) for row in rows]
    talkgroups = [
        next(
            (
                str(Identity(one["scheme"], one["value"], one.get("network", "")))
                for one in row["who"] or []
                if one["role"] == "group"
            ),
            None,
        )
        for row in rows
    ]
    named_rows = await matching.named_or_suggested(conn, channels, talkgroups)
    found = []
    for row, (channel_name, suggestion) in zip(rows, named_rows, strict=True):
        item = _public(match, row, named) | {"channel_name": channel_name}
        if suggestion:
            item["suggestion"] = suggestion
        found.append(item)
    return found


def _public(match: Match, row: dict[str, Any], named: dict[str, str]) -> dict[str, Any]:
    who, marks, corrected = row.pop("who") or [], iter(row.pop("marks")), row.pop("corrected")

    # Keep private parties for matching, but display each public role just once.
    # A role seen in one network keeps that scope; several networks collapse to public.
    def public_roles(people):
        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        networks: dict[tuple[str, str, str], set[str]] = {}
        for p in people:
            key = (p["scheme"], p["value"], p["role"])
            grouped.setdefault(key, dict(p))
            networks.setdefault(key, set()).add(p.get("network", ""))
        for key, entry in grouped.items():
            seen = networks[key]
            entry["network"] = next(iter(seen)) if len(seen) == 1 else ""
        return grouped.values()

    roles = match.filter.roles
    matched: list[dict[str, Any]] = []
    for term in match.terms:
        places = [place for place in [next(marks) for _ in term.marks] if place]
        parties = {one.party for one in term.people}
        here = [
            one
            for one in who
            if one["party"] in parties
            and (isinstance(term.asked, Word) or not roles or one["role"] in roles)
        ]
        found: dict[str, Any] = {"asked": _asked(term), "in": places}
        if here:
            shown = [
                (
                    str(Identity(one["scheme"], one["value"], one.get("network", ""))),
                    one["role"],
                )
                for one in public_roles(here)
            ]
            by_name = any(one in term.called for one, _ in shown)
            by_value = any(one not in term.called for one, _ in shown)
            found["in"] = [*["identity"] * by_value, *["name"] * by_name, *places]
            found["identities"] = [{"id": one, "role": role} for one, role in shown]
        matched.append(found)
    for part, changed in zip(match.filter.fields, corrected, strict=False):
        matched.append(
            {"asked": f"{part.name}:{_shown(part)}", "in": ["correction" if changed else "field"]}
        )
    identities = []
    for one in public_roles(who):
        network = one.get("network", "")
        identities.append(
            {
                "id": str(Identity(one["scheme"], one["value"], network)),
                "scheme": one["scheme"],
                "value": one["value"],
                "network": network,
                "name": matching.name_for(named, one["scheme"], one["value"], network),
                "stored": matching.stored_for(named, one["scheme"], one["value"], network),
                "role": one["role"],
            }
        )
    order = {
        "device": 0,
        "sender": 1,
        "source": 2,
        "address-0": 3,
        "address-1": 4,
        "address-2": 5,
    }
    primary = min(
        identities,
        key=lambda one: (order.get(one["role"], 9), one["scheme"], one["value"]),
        default=None,
    )
    text = None if row["encrypted"] else content.words(row, row["text"])
    row["header_only"] = bool(row.get("header_only"))
    if row.get("key_source") is None:
        row.pop("key_source", None)
    row |= {
        "recording": row["recording"].hex,
        "t": stamp(row["t"]),
        "text": text and text[:_SNIPPET],
        "sound": row["mp3"] is not None and not row["encrypted"] and row["type"] in files.AUDIBLE,
    }
    if row["transcript"] is None:
        del row["transcript"]
    if row["kind"] == "call" and (metadata := content.call_metadata(row, row["type"])):
        row["call_metadata"] = metadata
    if unconfirmed_sensor(row["type"], row["fields"]):
        row["unconfirmed"] = True
    for name in ("path", "mp3", "fields"):
        del row[name]
    return {
        **row,
        "identities": identities,
        "matched": matched,
        "primary_party": (
            f"{primary['scheme']}::{primary['value']}" if primary is not None else None
        ),
    }


def _shown(part: Field) -> str:
    return str(part.value).lower() if isinstance(part.value, bool) else str(part.value)


def _hours(start: datetime | None, end: datetime | None) -> tuple[str, str, dict[str, Any]]:
    """SQL over "hour" for the whole hours in a time range, over "t" for the rest, and values."""
    up = start.replace(minute=0, second=0, microsecond=0) if start else None
    if start and up and up < start:
        up += _HOUR
    down = end.replace(minute=0, second=0, microsecond=0) if end else None
    whole, rest = ["TRUE"], []
    if up and down and up >= down:  # no whole hour in it
        up, down = None, None
        whole, rest = ["FALSE"], ["(t>=%(_start)s AND t<%(_end)s)"]
    if up:
        whole.append("hour>=%(_up)s")
        rest.append("(t>=%(_start)s AND t<%(_up)s)")
    if down:
        whole.append("hour<%(_down)s")
        rest.append("(t>=%(_down)s AND t<%(_end)s)")
    values = {"_start": start, "_end": end, "_up": up, "_down": down}
    return " AND ".join(whole), " OR ".join(rest) or "FALSE", values


async def _uses(
    conn: AsyncConnection,
    people: list[Person],
    given: Filter,
    *,
    grouped: bool = False,
    direct: bool = False,
    dedupe: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Count each public identity once per role and kind, across its network parties."""
    whole, rest, values = _hours(given.start, given.end)
    if direct:
        # An incomplete summary cannot tell us which networks have been counted.
        whole = "FALSE"
        rest = """(%(_start)s::timestamptz IS NULL OR x.t>=%(_start)s)
            AND (%(_end)s::timestamptz IS NULL OR x.t<%(_end)s)"""
    discount = ""
    if grouped or dedupe:
        targets = "SELECT event_id FROM event_party WHERE party_id=ANY(%(_parties)s)"
        readings = await tunings.readings(conn, targets, None)
        discount = f"""UNION ALL SELECT n.public_id,x.role,g.kind,1-count(DISTINCT g.id) FROM ({readings}) g
            JOIN event_party x ON x.event_id=g.id JOIN selected n ON n.party_id=x.party_id
            WHERE x.party_id=ANY(%(_parties)s)
            AND (%(_start)s::timestamptz IS NULL OR x.t>=%(_start)s)
            AND (%(_end)s::timestamptz IS NULL OR x.t<%(_end)s)
            GROUP BY 1,2,3,g.recording,g.best HAVING count(*)>1"""
    rows = await _dicts(
        conn,
        f"""WITH selected(party_id,public_id,number) AS (
            SELECT * FROM unnest(%(_parties)s::bigint[],%(_ids)s::text[],%(_numbers)s::bigint[]))
        SELECT public_id,role,kind,sum(events)::bigint AS events FROM (
            SELECT n.public_id,h.role,h.kind,h.events FROM (SELECT DISTINCT public_id,number FROM selected) n
                JOIN viewer_derived.party_hour h ON h.identity=n.number WHERE {whole}
            UNION ALL SELECT n.public_id,x.role,e.kind::text,count(DISTINCT x.event_id)
            FROM event_party x JOIN selected n ON n.party_id=x.party_id
            CROSS JOIN LATERAL (SELECT * FROM event WHERE id=x.event_id OFFSET 0) e
            WHERE x.party_id=ANY(%(_parties)s) AND ({rest.replace("(t", "(x.t").replace("AND t", "AND x.t")})
            GROUP BY 1,2,3 {discount}) f
        GROUP BY 1,2,3 ORDER BY 1,4 DESC,2,3""",
        values
        | {
            "_parties": [one.party for one in people],
            "_ids": [one.id for one in people],
            "_numbers": [one.number for one in people],
        },
    )
    found: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        found.setdefault(row.pop("public_id"), []).append(row)
    return found


_BY_HOUR = {"kinds", "types", "checks", "frequencies", "receivers", "recordings"}


def _only(given: Filter, *names: str) -> bool:
    """Whether a filter has no other part than these, apart from its time."""
    return given.json().keys() <= {*names, "from", "to", "routine"}


async def _summed(conn: AsyncConnection, match: Match) -> int | None:
    """An exact number from the loader's totals, or None when they cannot answer this filter."""
    given = match.filter
    if match.nothing:
        return 0
    # Audio is attached only to calls. The usual adjustment below removes later
    # arrivals and other tunings, including when only a copy has sound.
    if given.has == ("audio",) and given.json().keys() <= {"kinds", "has", "routine"}:
        return await _value(conn, "SELECT count(*) FROM call WHERE mp3 IS NOT NULL")
    if not _only(given, *_BY_HOUR) or not await refresh.existing(conn, "radio.recording_activity"):
        return None
    # Only filters using columns shared by the hourly totals and items can run here.
    timeless = Filter.read({k: v for k, v in given.json().items() if k not in ("from", "to")})
    plain = await matching.compile(conn, timeless)
    if match.kinds == ("frame",):
        plain.conditions = [one for one in plain.conditions if one != "e.kind<>'frame'"]
        plain.conditions.append("e.kind='frame'")
    whole, rest, values = _hours(given.start, given.end)
    where = plain.where or "TRUE"
    return await _value(
        conn,
        f"""SELECT (SELECT coalesce(sum(e.events),0) FROM radio.recording_activity e
                JOIN recording r ON r.id=e.recording_id WHERE {where} AND {whole})::bigint
            +(SELECT count(*) FROM event e JOIN recording r ON r.id=e.recording_id
                WHERE {where} AND ({rest}))""",
        plain.params | values,
    )


async def _named(conn: AsyncConnection, match: Match) -> int | None:
    """An exact number for one identity, or None when an item could count twice."""
    given = match.filter
    people = {one.party: one for term in match.terms for one in term.people}
    if (
        not _only(given, "identities", "roles", "kinds")
        or len(match.terms) != 1  # two identity filters must both fit the same item
        or not people
        or any(one.number is None for one in people.values())
        or (await _behind(conn, summaries.PARTIES))[0]
    ):
        return None
    keys = {(one.scheme, one.value) for one in people.values()}
    if len(keys) != 1:
        return None
    scheme, value = next(iter(keys))
    scoped = any(Identity.parse(who.id).network for who in given.identities if who.id)
    if scoped:
        uses = next(
            iter((await _uses(conn, list(people.values()), given, direct=True)).values()), []
        )
    else:
        [public] = await _dicts(
            conn,
            """SELECT id FROM viewer_derived.identity
            WHERE scheme=%(scheme)s AND value=%(value)s AND network='' LIMIT 1""",
            {"scheme": scheme, "value": value},
        )
        included = [
            Person(one.party, public["id"], one.scheme, one.value, one.name, "")
            for one in people.values()
        ]
        uses = next(iter((await _uses(conn, included, given)).values()), [])
    uses = [
        one
        for one in uses
        if (not given.roles or one["role"] in given.roles)
        and (match.kinds is None or one["kind"] in match.kinds)
    ]
    # A radio that is both sender and receiver of one item has it in two rows.
    if len({one["kind"] for one in uses}) != len(uses):
        return None
    total = sum(one["events"] for one in uses)
    if given.kinds or given.routine:
        return total
    # Frames with an edit of the owner are shown, and are not among the routine ones.
    edited = await _edited_frames(conn, given)
    return total - edited if match.kinds == ("frame",) else total + edited


async def _edited_frames(conn: AsyncConnection, given: Filter) -> int:
    asked = Filter.read(
        {k: v for k, v in given.json().items() if k != "routine"} | {"kinds": ["frame"]}
    )
    match = await matching.compile(conn, asked)
    return await _value(
        conn,
        f"""SELECT count(*) FROM (SELECT DISTINCT v.recording,v.key FROM viewer.item v
                JOIN viewer.edit d ON d.item=v.id WHERE v.kind='frame') f
            JOIN recording r ON r.uid=f.recording
            JOIN {store.KEYED_EVENT.format(w="f")}
            WHERE {match.where}""",
        match.params,
    )


async def _total(
    conn: AsyncConnection,
    match: Match,
    clock: Clock,
    token: _Token | None,
    purpose: str,
    given: Filter,
    anchor: datetime | None,
) -> dict[str, Any]:
    assert match.marker is not None
    if match.nothing:
        return {"count": 0, "state": "exact", "after": None}
    if not token:
        exact = await _summed(conn, match)
        if exact is None:
            exact = await _named(conn, match)
        if exact is not None:
            # Summaries count raw readings. Subtract raw arrivals first, then only
            # extra readings that match within the original page's marker.
            marker = paging._seal(paging._Place(match.marker))
            later = await arrivals(
                conn, match.filter, marker, routine=purpose == "routine", raw=True
            )
            if later["state"] == "exact":
                try:
                    async with clock.limit(conn):
                        query = await tunings.readings(conn, "", match)
                        copies = await _value(
                            conn,
                            f"""SELECT coalesce(sum(n-1),0)::bigint FROM (
                            SELECT count(*) n FROM ({query}) g WHERE fits GROUP BY best,recording) sets""",
                            match.params,
                        )
                    return {
                        "count": exact - later["count"] - copies,
                        "state": "exact",
                        "after": None,
                    }
                except errors.QueryCanceled:
                    pass  # count in steps instead
    counted = token.counted if token else 0
    found = await walk(
        conn,
        match,
        token.place if token else None,
        COUNTED + 1 - counted,
        clock,
        token.stretch if token else FIRST,
        transmissions=True,
    )
    counted += len(found.rows)
    if counted > COUNTED:
        return {"count": COUNTED, "state": "at least", "after": None}
    if found.place:
        following = _Token(
            match.marker, found.place, found.stretch, counted, match.document, anchor
        )
        return {
            "count": counted,
            "state": "working",
            "after": following.seal(purpose, given),
        }
    behind, _ = await _age(conn, match)
    return {"count": counted, "state": "stale" if behind else "exact", "after": None}


async def count(
    conn: AsyncConnection,
    given: Filter,
    after: str | None = None,
    *,
    listed: str | None = None,
    routine: bool = False,
    seconds: float = SECONDS,
) -> dict[str, Any]:
    """How many items match, or how many routine frames the filter leaves out.

    With "listed", the marker of a page, items that were loaded after that page do not count.

    "state" is exact; at least, when there are more; stale, when the search rows are behind; or
    working, when the time was up. A working count goes on with "after", and is a total so far.
    """
    clock = Clock(seconds)
    await conn.execute("SET LOCAL jit=off")
    purpose = "routine" if routine else "count"
    token = _Token.open(after, purpose, given) if after else None
    edge = await _edge(conn, given, token, listed)
    match = await matching.compile(
        conn, given, edge.marker, hidden=routine, document=edge.document, now=edge.anchor
    )
    return await _total(conn, match, clock, token, purpose, given, edge.anchor)


async def identities(conn: AsyncConnection, given: Filter, most: int = 20) -> dict[str, Any]:
    """The identities that a filter means, each with its items by role and kind in this time.

    Schemes stay distinct. An unscoped query combines networks into one public identity, while a
    scoped identity asks for just that network. Only the time of the filter counts here.
    """
    match = await matching.compile(conn, given)
    parties = {one.party: one for term in match.terms for one in term.people}
    scoped = any(Identity.parse(who.id).network for who in given.identities if who.id)
    if scoped:
        people = {one.id: one for one in parties.values()}
        shown = sorted(people.values(), key=lambda one: (one.scheme, one.value))[:most]
        selected = {one.id for one in shown}
        included = [one for one in parties.values() if one.id in selected]
        grouped = False
        direct = True
    else:
        keys = sorted({(one.scheme, one.value) for one in parties.values()})
        numbers: dict[tuple[str, str], int | None] = dict.fromkeys(keys)
        if keys:
            rows = await conn.execute(
                """SELECT scheme,value,id FROM viewer_derived.identity
                WHERE network='' AND (scheme,value) IN (SELECT * FROM unnest(%s::text[],%s::text[]))""",
                ([key[0] for key in keys], [key[1] for key in keys]),
            )
            numbers.update({(scheme, value): number async for scheme, value, number in rows})
        public_ids = [str(Identity(scheme, value)) for scheme, value in keys]
        named = await matching.names(conn, public_ids) if public_ids else {}
        public: dict[str, matching.Person] = {}
        for scheme, value in keys:
            public[str(Identity(scheme, value))] = matching.Person(
                min(
                    one.party
                    for one in parties.values()
                    if (one.scheme, one.value) == (scheme, value)
                ),
                numbers[scheme, value],
                scheme,
                value,
                matching.name_for(named, scheme, value),
                "",
                matching.stored_for(named, scheme, value),
            )
        shown = sorted(public.values(), key=lambda one: (one.scheme, one.value))[:most]
        selected = {one.id for one in shown}
        included = [
            matching.Person(
                one.party,
                public[str(Identity(one.scheme, one.value))].number,
                one.scheme,
                one.value,
                public[str(Identity(one.scheme, one.value))].name,
                "",
                public[str(Identity(one.scheme, one.value))].stored,
            )
            for one in parties.values()
            if str(Identity(one.scheme, one.value)) in selected
        ]
        grouped = True
        direct = False
    behind, state = await _behind(conn, summaries.PARTIES)
    uses = (
        await _uses(
            conn,
            included,
            given,
            grouped=grouped and not behind,
            direct=direct or behind,
            dedupe=scoped and not behind,
        )
        if included
        else {}
    )
    return {
        "identities": [
            {
                "id": one.id,
                "scheme": one.scheme,
                "value": one.value,
                "network": one.network,
                "name": one.name,
                "stored": one.stored,
                "uses": uses.get(one.id, []),
            }
            for one in shown
        ],
        "more": len(public if not scoped else people) > most,
        "state": "stale" if behind else "exact",
        **state,
    }


async def same_number(conn: AsyncConnection, numbers: list[str]) -> list[str]:
    """Identities whose value is exactly a number that was read as a frequency."""
    if not numbers:
        return []
    rows = await conn.execute(
        "SELECT DISTINCT scheme,value FROM party WHERE value=ANY(%s) ORDER BY 1,2 LIMIT 20",
        (numbers,),
    )
    return [str(Identity(scheme, value)) async for scheme, value in rows]


async def _after_match(
    conn: AsyncConnection,
    given: Filter,
    edge: paging._Place,
    match: Match,
    *,
    mixed: bool,
    routine: bool = False,
) -> str:
    where = match.where or "TRUE"
    if mixed and edge.document is not None:
        # A later transcript can only add a hit if this same event did not already fit.
        prior = await matching.compile(
            conn, given, edge.marker, hidden=routine, document=edge.document, now=edge.anchor
        )
        before, _ = language._take(match, prior)
        where += f" AND ({before}) IS NOT TRUE"
    return where


async def arrivals(
    conn: AsyncConnection, given: Filter, marker: str, *, routine: bool = False, raw: bool = False
) -> dict[str, Any]:
    """How many matching items, or routine frames left out, were loaded after the first page."""
    await conn.execute("SET LOCAL jit=off")
    edge = paging._open(marker)
    match = await matching.compile(conn, given, hidden=routine, now=edge.anchor)
    transcripts = _transcripts(given)
    mixed = transcripts and "transcript" not in given.has
    where = await _after_match(conn, given, edge, match, mixed=mixed, routine=routine)
    if not raw:
        later, _ = edge.later(transcripts=transcripts, events=mixed)
        targets = f"SELECT id FROM event WHERE {later}"
        if transcripts and not mixed:
            targets += " AND kind='call'"
        omitted = await tunings.others(conn, match, targets)
        where += f" AND e.id NOT IN ({omitted})"
    return await paging.arrivals(
        conn,
        marker,
        where=where,  # ty: ignore[invalid-argument-type]  SQL from the filter compiler
        params=match.params,
        transcripts=transcripts,
        events=mixed,
    )


async def freeze(
    conn: AsyncConnection, given: Filter, marker: str | None = None
) -> tuple[UUID, int]:
    """Write down every matching item in one statement, and return the list and its exact size.

    With the marker of a page, items that were loaded after that page are left out.
    """
    await conn.execute("SET LOCAL jit=off")
    edge = paging._open(marker) if marker else None
    match = await matching.compile(
        conn,
        given,
        edge.marker if edge else None,
        document=edge.document if edge else None,
        now=edge.anchor if edge else None,
    )
    where = f"{match.where or 'TRUE'} AND {await candidates(conn, match)}"
    where += f" AND e.id NOT IN ({await tunings.others(conn, match)})"
    return await bulk.freeze(conn, where, match.params)  # ty: ignore[invalid-argument-type]
