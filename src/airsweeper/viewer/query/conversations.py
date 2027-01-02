"""Conversations with a call that fits a filter: pages, counts, arrivals and frozen lists.

By default the list is walked call by call, and a conversation stands at its newest call
that fits. When a page meets a conversation, it asks whether a newer call of it fits too. If so, an
earlier page has shown it. Other orders rank the matching groups at once. Both kinds of cursor
expire when the grouping of the calls in the original list changes.

A call that is in no conversation, such as one that is not grouped yet, stands alone.
"""

from __future__ import annotations

import hmac
import re
from dataclasses import replace
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection, errors

from airsweeper.viewer import content, files, paging, refresh
from airsweeper.viewer.edits import boundaries, bulk
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.paging import COUNTED, stamp
from airsweeper.viewer.query import conversation_order, search
from airsweeper.viewer.query import match as matching
from airsweeper.viewer.query.filter import Filter, Word
from airsweeper.viewer.query.match import Match
from airsweeper.viewer.query.search import SECONDS, _age, _dicts, _empty, _Token, _value
from airsweeper.viewer.query.walk import FIRST, Clock, Place, Row, _before, candidates, walk

_STEP = 5_000  # calls that a count looks at in one go
_WORDS = 300  # characters of a text on a card
_AROUND = 100  # characters before a word that was found
_SPEAKERS = 6

# What a card says. Each call of these conversations is read once, and "fits" is the filter.
# On a monthly copy, "event" is a union that a join cannot look into by id. LATERAL with OFFSET 0
# asks for one id at a time, and the kind leaves out the frames.
_CARDS = (
    """WITH line AS MATERIALIZED (
        SELECT m.conversation AS id,m.ordinal,m.call,m.copy_of FROM {members} m
            WHERE m.conversation=ANY(%(_groups)s)
        UNION ALL SELECT 'call '||one,0,one,NULL FROM unnest(%(_alone)s::bigint[]) one),
    known AS MATERIALIZED (SELECT line.*,e.event_key AS key,r.uid AS recording,e.uid,e.t,e.seconds,e.freq_hz,
            {encrypted} AS encrypted,{protection} AS protection,
            {header_only} AS header_only,{key_source} AS key_source,
            coalesce(p.name,'') AS type,
            p.title,w_c.mp3 IS NOT NULL AS stored,({said}) AS said,
            ({done}) AS transcribed,({where}) AS fits
        FROM line CROSS JOIN LATERAL (SELECT * FROM event WHERE id=line.call AND kind='call' OFFSET 0) e
        JOIN recording r ON r.id=e.recording_id
        LEFT JOIN call w_c ON w_c.event_id=e.id LEFT JOIN protocol p ON p.id=e.protocol_id
        {preview})
    SELECT id,count(*) FILTER (WHERE copy_of IS NULL) AS calls,
        count(DISTINCT coalesce(copy_of,call)) FILTER (WHERE fits) AS matching,
        count(DISTINCT coalesce(copy_of,call)) FILTER (WHERE transcribed) AS transcribed,
        (array_agg(call ORDER BY t,uid,recording) FILTER (WHERE fits))[1] AS first_match,
        (array_agg(call ORDER BY ordinal))[1] AS first_call,min(t) AS start,
        max(t+coalesce(seconds,0)*interval '1 second') AS end,bool_and(encrypted) AS encrypted,
        bool_or(encrypted) AS some_encrypted,
        (array_agg(protection ORDER BY t,uid,recording) FILTER (WHERE fits))[1] AS protection,
        (array_agg(header_only ORDER BY t,uid,recording) FILTER (WHERE fits))[1] AS header_only,
        (array_agg(key_source ORDER BY t,uid,recording) FILTER (WHERE fits))[1] AS key_source,
        bool_or(stored AND copy_of IS NULL AND NOT encrypted) AS stored,(array_agg(freq_hz ORDER BY ordinal))[1] AS freq_hz,
        (array_agg(type ORDER BY ordinal))[1] AS type,(array_agg(title ORDER BY ordinal))[1] AS title,
        (array_agg(call ORDER BY ordinal) FILTER (WHERE said AND NOT encrypted))[1] AS first_said,
        array_agg(key ORDER BY ordinal) FILTER (WHERE copy_of IS NULL) AS keys,
        array_agg(recording ORDER BY ordinal) FILTER (WHERE copy_of IS NULL) AS recordings,
        array_agg(CASE WHEN stored AND NOT encrypted THEN type END ORDER BY ordinal)
            FILTER (WHERE copy_of IS NULL) AS audio_types
    FROM known GROUP BY id""".replace(
        "{encrypted}", content.ENCRYPTED.replace("c.status", "w_c.status")
    )
    .replace(
        "{protection}",
        content.protection_sql(content.ENCRYPTED.replace("c.status", "w_c.status")),
    )
    .replace(
        "{header_only}",
        content.header_only_sql(content.ENCRYPTED.replace("c.status", "w_c.status")),
    )
    .replace("{key_source}", content.KEY_SOURCE)
)
# One call for each speaker is enough to know who it is, however long they talked.
_PEOPLE = """SELECT o.id,o.first,q.scheme,q.value,q.network,x.role FROM (
        SELECT m.conversation AS id,min(m.ordinal) AS first,min(m.call) AS call FROM {members} m
            WHERE m.conversation=ANY(%(_groups)s) GROUP BY m.conversation,m.speaker
        UNION ALL SELECT 'call '||one,0,one FROM unnest(%(_alone)s::bigint[]) one) o
    JOIN event_party x ON x.event_id=o.call JOIN party q ON q.id=x.party_id
    ORDER BY o.id,o.first,x.role,q.scheme,q.value,q.network"""
_NO_MEMBERS = """(SELECT NULL::text AS conversation,NULL::int AS ordinal,NULL::bigint AS call,
    NULL::bigint AS copy_of,NULL::text AS speaker,NULL::float8 AS gap_seconds WHERE false)"""


async def _members(conn: AsyncConnection) -> str:
    """The table of members. A copy that was never grouped has none."""
    return (await membership(conn)).relation


async def membership(conn: AsyncConnection) -> boundaries.Membership:
    """Use the same effective groups for cards, searches and conversation playback."""
    there = await refresh.existing(conn, "radio.conversation_members")
    return await boundaries.overlay(conn, "radio.conversation_members" if there else _NO_MEMBERS)


def _calls(given: Filter) -> Filter:
    if given.kinds not in ((), ("call",)):
        raise Problem("bad_filter", "Only calls are in conversations.")
    return replace(given, kinds=("call",))


async def _begin(
    conn: AsyncConnection, given: Filter, after: str | None, listed: str | None, purpose: str
) -> tuple[Match, _Token | None, paging._Place]:
    await conn.execute("SET LOCAL jit=off")
    token = _Token.open(after, purpose, given) if after else None
    edge = await search._edge(conn, given, token, listed)
    match = await matching.compile(
        conn, given, edge.marker, document=edge.document, now=edge.anchor
    )
    return match, token, edge


async def _new(
    conn: AsyncConnection, match: Match, members: str, rows: list[Row], top: Place | None
) -> list[str | None]:
    """The conversation of each of these calls, or None if a call at or before "top" stood for it."""
    if not rows:
        return []
    found = await _dicts(
        conn,
        f"SELECT m.call,m.conversation FROM {members} m WHERE m.call=ANY(%(_events)s)",
        {"_events": [row.event for row in rows]},
    )
    group = {one["call"]: one["conversation"] for one in found}
    shown: set[str] = set()
    if top and group:
        below, values = _before(top, "e", "e.uid", "r.uid")
        # The last member is at the end, so only a conversation that reaches past "top" is read.
        seen = await _dicts(
            conn,
            f"""SELECT g.id FROM unnest(%(_groups)s::text[]) g(id)
            WHERE (SELECT e.t FROM {members} m CROSS JOIN LATERAL
                        (SELECT t FROM event WHERE id=m.call AND kind='call' OFFSET 0) e
                    WHERE m.conversation=g.id ORDER BY m.ordinal DESC LIMIT 1)>=%(_t)s
                AND EXISTS(SELECT FROM {members} m CROSS JOIN LATERAL
                        (SELECT * FROM event WHERE id=m.call AND kind='call' OFFSET 0) e
                    JOIN recording r ON r.id=e.recording_id
                    WHERE m.conversation=g.id AND e.t>=%(_t)s AND NOT ({below}) AND {match.where})""",
            match.params | values | {"_groups": sorted(set(group.values()))},
        )
        shown = {one["id"] for one in seen}
    names = [group.get(row.event, f"call {row.event}") for row in rows]
    return [None if name in shown else name for name in names]


async def page(
    conn: AsyncConnection,
    given: Filter,
    after: str | None = None,
    limit: int = 50,
    seconds: float = SECONDS,
    *,
    sort: str = "newest",
) -> dict[str, Any]:
    """Conversations with a call that fits, newest first by default.

    The reply has the parts that search.page() has. The key of a card is its earliest call that fits.
    """
    given = _calls(given)
    clock = Clock(seconds)
    purpose = conversation_order.purpose(sort)
    cursor, _, signature = (after or "").rpartition(".")
    if after and not cursor:
        raise conversation_order.expired()
    match, token, edge = await _begin(conn, given, cursor, None, purpose)
    effective = await membership(conn)
    members = effective.relation
    groups = await conversation_order.partition(conn, match, effective, clock) if token else None
    if groups and (
        not signature.isascii()
        or not hmac.compare_digest(signature, search._sign(groups, given, cursor))
    ):
        raise conversation_order.expired()
    place, stretch = (token.place, token.stretch) if token else (None, FIRST)
    chosen: dict[str, float | None] = {}
    if sort != "newest":
        chosen, place = await conversation_order.ranked(
            conn, match, members, sort, place, limit, clock
        )
    while sort == "newest":
        found = await walk(conn, match, place, max(20, 2 * limit), clock, stretch)
        stretch = found.stretch
        last = place
        full = False
        for row, name in zip(
            found.rows, await _new(conn, match, members, found.rows, place), strict=True
        ):
            if name and name not in chosen:
                if len(chosen) == limit:
                    full = True
                    break
                chosen[name] = None
            last = row.place
        place = last if full else found.place
        if token and place is not None and place >= token.place:
            # Preparing a snapshot can use the whole budget before walk takes
            # its first step. Never return the same continuation indefinitely.
            raise conversation_order.expired()
        if full or place is None or clock.left <= 0.05:
            break
    behind, state = await _age(conn, match)
    empty, last = None, None
    if not chosen and not after and not place:
        empty, last = await _empty(conn, match, behind)
    following = (
        _Token(edge.marker, place, stretch, document=edge.document, anchor=edge.anchor).seal(
            purpose, given
        )
        if place
        else None
    )
    if following:
        groups = groups or await conversation_order.partition(conn, match, effective, clock)
        following += "." + search._sign(groups, given, following)
    return {
        "sort": sort,
        "items": await _cards(conn, match, members, chosen),
        "after": following,
        "marker": paging._seal(edge),
        "complete": place is None,
        "searched_back_to": stamp(place.t) if place and sort == "newest" else None,
        "empty": empty,
        "captured": empty != "no_capture",
        "last_recorded": last,
        "notes": match.notes,
        "indexing": behind,
        **state,
    }


def _around(text: str, words: list[str]) -> dict[str, Any]:
    """The part of a text with the first word that was found in it, and where in that part it is."""
    hits = [
        hit
        for word in words
        if (hit := re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.IGNORECASE))
    ]
    if not hits:
        return {"text": text[:_WORDS], "at": None}
    hit = min(hits, key=lambda one: one.start())
    first = max(0, hit.start() - _AROUND)
    if first:
        first = text.find(" ", first, hit.start()) + 1 or first
    part = text[first : first + _WORDS]
    cut = "…" if first else ""
    shift = len(cut) - first
    return {
        "text": cut + part + ("…" if first + _WORDS < len(text) else ""),
        "at": [hit.start() + shift, min(hit.end() + shift, len(cut) + len(part))],
    }


async def _said(conn: AsyncConnection, events: set[int]) -> dict[int, str]:
    """What was said in these calls, as far as a card may show it."""
    rows = await _dicts(
        conn,
        f"""SELECT e.id,s.transcript,r.path,c.mp3,e.fields FROM event e
        JOIN recording r ON r.id=e.recording_id
        JOIN viewer_derived.search_item s ON s.recording=r.uid AND s.uid=e.uid AND s.event=e.id AND s.t=e.t
        LEFT JOIN call c ON c.event_id=e.id
        WHERE e.kind='call' AND e.id=ANY(%(_events)s) AND s.transcript<>'' AND NOT {content.ENCRYPTED}""",
        {"_events": sorted(events)},
    )
    return {row["id"]: content.words(row, row["transcript"]) or "" for row in rows}


async def _cards(
    conn: AsyncConnection,
    match: Match,
    members: str,
    chosen: dict[str, float | None],
    *,
    previews: bool = True,
) -> list[dict[str, Any]]:
    if not chosen:
        return []
    alone = [int(name[5:]) for name in chosen if name.startswith("call ")]
    groups = {"_groups": [name for name in chosen if not name.startswith("call ")], "_alone": alone}
    done, said, preview = "FALSE", "FALSE", ""
    if previews:
        done = (await matching.transcript(conn, match, predicate=True)).replace("c.", "w_c.")
        said = "coalesce(w_s.transcript,'')<>''"
        preview = """LEFT JOIN viewer_derived.search_item w_s ON w_s.recording=r.uid AND w_s.uid=e.uid
            AND w_s.event=e.id AND w_s.t=e.t"""
    query = (
        _CARDS.replace("{members}", members)
        .replace("{done}", done)
        .replace("{said}", said)
        .replace("{preview}", preview)
        .replace("{where}", match.where)
    )
    rows = {row["id"]: row for row in await _dicts(conn, query, match.params | groups)}
    people: dict[str, list[dict[str, Any]]] = {}
    for one in await _dicts(conn, _PEOPLE.replace("{members}", members), groups):
        people.setdefault(one["id"], []).append(one)
    named = await matching.names(conn)
    events = [row["first_match"] for row in rows.values()]
    first = {
        (one["key"], one["recording"]): one
        for one in await search._items(conn, match, events, previews=previews)
    }
    numbers = await _dicts(
        conn,
        """SELECT e.id,e.event_key,r.uid,c.slot,c.colour,e.fields FROM event e
        JOIN recording r ON r.id=e.recording_id LEFT JOIN call c ON c.event_id=e.id
        WHERE e.kind='call' AND e.id=ANY(%(_e)s)""",
        {"_e": events},
    )
    keys = {one["id"]: (one["event_key"], one["uid"].hex) for one in numbers}
    metadata = {one["id"]: one for one in numbers}
    spoken = (
        await _said(conn, {row["first_said"] for row in rows.values()} - {None} | set(events))
        if previews
        else {}
    )
    words = [term.asked.text for term in match.terms if isinstance(term.asked, Word)]
    order = list(chosen)
    channels = [
        matching.channel_identities([rows[name]["type"]], rows[name]["freq_hz"]) for name in order
    ]
    talkgroups = [
        next(
            (
                str(search.Identity(one["scheme"], one["value"], one["network"]))
                for one in people.get(name, [])
                if one["role"] == "group"
            ),
            None,
        )
        for name in order
    ]
    named_rows = await matching.named_or_suggested(conn, channels, talkgroups)
    cards = []
    for name, (channel_name, suggestion) in zip(order, named_rows, strict=True):
        length = chosen[name]
        opening = metadata[rows[name]["first_match"]]
        cards.append(
            _card(
                rows[name],
                people.get(name, []),
                named,
                first[keys[rows[name]["first_match"]]],
                spoken,
                words,
            )
            | {
                "channel_name": channel_name,
                "slot": opening["slot"],
                "colour": opening["colour"],
                **content.call_access(opening["fields"]),
            }
            | ({"suggestion": suggestion} if suggestion else {})
            | ({"matching_seconds": length} if length is not None else {})
        )
    return cards


def _card(
    row: dict[str, Any],
    people: list[dict[str, Any]],
    named: dict[str, str],
    call: dict[str, Any],
    spoken: dict[int, str],
    words: list[str],
) -> dict[str, Any]:
    speakers: dict[str, dict[str, Any]] = {}
    to = None
    for one in people:
        who = search.Identity(one["scheme"], one["value"], one["network"])
        said = {
            "id": str(who),
            "scheme": who.scheme,
            "value": who.value,
            "network": who.network,
            "name": matching.name_for(named, who.scheme, who.value, who.network),
            "stored": matching.stored_for(named, who.scheme, who.value, who.network),
        }
        if one["role"] in ("sender", "source", "device"):
            speakers.setdefault(str(who), said)
        elif one["role"] in ("group", "receiver") and not to:
            to = said | {"scheme": one["scheme"]}
    secret = row["encrypted"]
    begins, matched = spoken.get(row["first_said"]), spoken.get(row["first_match"])
    return {
        "key": call["key"],
        "recording": call["recording"],
        "protection": row["protection"],
        "header_only": bool(row["header_only"]),
        **({"key_source": row["key_source"]} if row["key_source"] is not None else {}),
        "start": stamp(row["start"]),
        "seconds": (row["end"] - row["start"]).total_seconds(),
        "calls": row["calls"],
        "matching": row["matching"],
        "transcribed": row["transcribed"],
        "matched": call["matched"],
        **({"call_metadata": call["call_metadata"]} if "call_metadata" in call else {}),
        "tags": call["tags"],
        "speakers": list(speakers.values())[:_SPEAKERS],
        "more_speakers": max(0, len(speakers) - _SPEAKERS),
        "to": to,
        "freq_hz": row["freq_hz"],
        "type": row["type"],
        "title": row["title"],
        "encrypted": secret,
        "some_encrypted": row["some_encrypted"],
        "sound": not secret and row["stored"] and row["type"] in files.AUDIBLE,
        "first_words": begins[:_WORDS] if begins else None,
        # The words of the call that stands for the card, if the search was for words.
        "found": _around(matched, words) if words and matched else None,
        # What an action on the card gets. A copy is the same call, so it is not among them.
        "members": [
            {"key": key, "recording": uid.hex, "sound": protocol in files.AUDIBLE}
            for key, uid, protocol in zip(
                row["keys"] or [], row["recordings"] or [], row["audio_types"] or [], strict=True
            )
        ],
    }


async def count(
    conn: AsyncConnection,
    given: Filter,
    after: str | None = None,
    *,
    listed: str | None = None,
    seconds: float = SECONDS,
) -> dict[str, Any]:
    """How many conversations have a call that fits. "state" is as for search.count()."""
    given = _calls(given)
    clock = Clock(seconds)
    match, token, edge = await _begin(conn, given, after, listed, "count conversations")
    members = await _members(conn)
    if token is None and given == Filter(kinds=("call",)):
        # The loader writes one call per call event in the same transaction.
        # Its key is the event number, so the page marker works without reading
        # the events in time order. Ungrouped calls each have their own card.
        try:
            async with clock.limit(conn):
                total = await _value(
                    conn,
                    f"""SELECT count(DISTINCT m.conversation)
                        + count(*) FILTER (WHERE m.conversation IS NULL)
                    FROM radio.call c LEFT JOIN {members} m ON m.call=c.event_id
                    WHERE c.event_id<=%s""",
                    (edge.marker,),
                )
        except errors.QueryCanceled:
            pass  # Continue in smaller steps with the time left.
        else:
            if total > COUNTED:
                return {"count": COUNTED, "state": "at least", "after": None}
            return {"count": total, "state": "exact", "after": None}
    counted, place, stretch = (
        (token.counted, token.place, token.stretch) if token else (0, None, FIRST)
    )
    while True:
        found = await walk(conn, match, place, _STEP, clock, stretch)
        counted += len(
            {name for name in await _new(conn, match, members, found.rows, place) if name}
        )
        place, stretch = found.place, found.stretch
        if counted > COUNTED:
            return {"count": COUNTED, "state": "at least", "after": None}
        if not place:
            behind, _ = await _age(conn, match)
            return {"count": counted, "state": "stale" if behind else "exact", "after": None}
        if clock.left <= 0.05:
            following = _Token(
                edge.marker, place, stretch, counted, edge.document, edge.anchor
            ).seal("count conversations", given)
            return {"count": counted, "state": "working", "after": following}


async def arrivals(conn: AsyncConnection, given: Filter, marker: str) -> dict[str, Any]:
    """How many conversations got a call that fits since a page."""
    await conn.execute("SET LOCAL jit=off")
    edge = paging._open(marker)
    given = _calls(given)
    match = await matching.compile(conn, given, now=edge.anchor)
    transcripts = search._transcripts(given)
    mixed = transcripts and "transcript" not in given.has
    later, number = edge.later(transcripts=transcripts, events=mixed)
    where = await search._after_match(conn, given, edge, match, mixed=mixed)
    values = {"_marker": number, "_event_marker": edge.marker, "_most": COUNTED + 1}
    [row] = await _dicts(
        conn,
        f"""SELECT count(*) AS calls,count(DISTINCT coalesce(m.conversation,'call '||f.id)) AS n FROM (
            SELECT e.id FROM event e JOIN recording r ON r.id=e.recording_id
            WHERE e.{later} AND {where} LIMIT %(_most)s) f
        LEFT JOIN {await _members(conn)} m ON m.call=f.id""",
        match.params | values,
    )
    return {"count": row["n"], "state": "exact" if row["calls"] <= COUNTED else "at least"}


async def freeze(
    conn: AsyncConnection, given: Filter, marker: str | None = None
) -> tuple[UUID, int]:
    """Write down every call of the conversations that have one that fits, without the copies."""
    await conn.execute("SET LOCAL jit=off")
    listed = paging._open(marker) if marker else None
    edge = listed.marker if listed else None
    match = await matching.compile(
        conn,
        _calls(given),
        edge,
        document=listed.document if listed else None,
        now=listed.anchor if listed else None,
    )
    members = await _members(conn)
    before = f"AND n.call<={match.value(edge)}" if edge is not None else ""
    where = f"""e.kind='call' AND e.id IN (WITH hit AS MATERIALIZED (SELECT e.id FROM event e
            JOIN recording r ON r.id=e.recording_id WHERE {match.where} AND {await candidates(conn, match)}),
        held AS MATERIALIZED (SELECT hit.id,m.conversation FROM hit LEFT JOIN {members} m ON m.call=hit.id)
        SELECT n.call FROM {members} n WHERE n.copy_of IS NULL {before}
            AND n.conversation IN (SELECT conversation FROM held)
        UNION SELECT id FROM held WHERE conversation IS NULL)"""
    return await bulk.freeze(conn, where, match.params)  # ty: ignore[invalid-argument-type]
