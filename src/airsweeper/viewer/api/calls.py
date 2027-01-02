"""Conversations: the calls that belong together, in time order, for any one of them.

A conversation has no public identifier. Its own is the key of its first call, and that changes when
an earlier call is loaded. So every address names a call, and any call of a conversation will do.

A call may be heard only through viewer.files, which asks again each time. What is said here about
its audio is only for showing.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from airsweeper import listen_conversations
from airsweeper.viewer import content, files, ids, receptions, refresh
from airsweeper.viewer.api import call_speech, during, voices
from airsweeper.viewer.api.changes import body
from airsweeper.viewer.api.items import transcript_barred, transcript_metadata
from airsweeper.viewer.api.search import _filter, _limit, frozen
from airsweeper.viewer.api.summary import _open, _public
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.names import title
from airsweeper.viewer.paging import stamp
from airsweeper.viewer.query import conversations
from airsweeper.viewer.query.match import (
    channel_identities,
    name_for,
    named_or_suggested,
    names,
    stored_for,
)
from airsweeper.viewer.refresh import identities

HALF = 100  # calls on each side of the one that was asked for
_CHOICES = 50
_USUAL_LIMIT = 4  # seconds, which the grouping uses for a type without a limit of its own
_SENDER = ("sender", "source", "device")
Row = dict[str, Any]

_GROUP = """SELECT m.conversation,g.version,g.reason,g.uncertain<>0 AS uncertain,g.start_utc AS start,
    g.end_utc AS end FROM conversation_members m JOIN conversations g ON g.id=m.conversation
    WHERE m.call=%(id)s"""
# "before" is the call or the best copy of it that comes just before. The same one means a copy.
_LINE = """SELECT call,copy_of,speaker,gap_seconds,row_number() OVER w AS n,count(*) OVER () AS total,count(copy_of) OVER () AS copies,
    count(*) OVER (PARTITION BY coalesce(copy_of,call)) AS tunings,
    lag(coalesce(copy_of,call)) OVER w AS before FROM ({playback}) members
    WINDOW w AS (ORDER BY ordinal)"""
_ALONE = """SELECT %(id)s::bigint AS call,NULL::bigint AS copy_of,NULL::text AS speaker,
    0::float8 AS gap_seconds,1::bigint AS n,1::bigint AS total,0::bigint AS copies,1 AS tunings,NULL::bigint AS before"""
_CALLS = (
    """WITH line AS ({line})
    SELECT l.call AS id,l.copy_of AS original,l.tunings,c.audio_seconds,l.n,l.total,l.copies,l.gap_seconds,l.speaker,
        l.before IS NOT NULL AND l.before<>coalesce(l.copy_of,l.call) AS joined,
        o.event_key AS copy_of,e.event_key AS key,r.uid AS recording,e.t,e.seconds,e.freq_hz,
        p.name AS type,p.title,c.status,c.slot,c.colour,c.mp3 IS NOT NULL AS stored,
        {encrypted} AS encrypted,{protection} AS protection,{header_only} AS header_only,
        {key_source} AS key_source,r.radio AS receiver,r.path,c.mp3,e.fields,c.restricted,c.historical_reason,
        (SELECT d.text FROM document d WHERE d.event_id=e.id AND d.part='transcript') AS joined_text,
        (SELECT jsonb_agg(jsonb_build_object('role',x.role,'scheme',q.scheme,'value',q.value,
            'network',q.network) ORDER BY x.role,q.scheme,q.value,q.network)
            FROM event_party x JOIN party q ON q.id=x.party_id
            WHERE x.event_id=e.id) AS who
    FROM line l CROSS JOIN LATERAL (SELECT * FROM event WHERE id=l.call AND kind='call' OFFSET 0) e JOIN call c ON c.event_id=e.id
    JOIN recording r ON r.id=e.recording_id LEFT JOIN protocol p ON p.id=e.protocol_id
    LEFT JOIN LATERAL (SELECT event_key FROM event WHERE id=l.copy_of AND kind='call' OFFSET 0) o ON true
    WHERE l.n BETWEEN (SELECT n FROM line WHERE call=%(id)s)+%(low)s
        AND (SELECT n FROM line WHERE call=%(id)s)+%(high)s ORDER BY l.n""".replace(
        "{encrypted}", content.ENCRYPTED
    )
    .replace("{protection}", content.protection_sql(content.ENCRYPTED))
    .replace("{header_only}", content.header_only_sql(content.ENCRYPTED))
    .replace("{key_source}", content.KEY_SOURCE)
)
_HEARD = """SELECT v.event_id,v.model,v.version,v.state,v.text,v.segments,v.score,v.attempts,
        t.failure,v.run_started FROM call_transcript v
    LEFT JOIN transcript t ON t.event_key=v.event_key AND t.model=v.model
    WHERE v.event_id=ANY(%(ids)s) ORDER BY t.priority,v.model"""
_CARD_CALLS = f"""SELECT e.id,k.key,k.recording,c.audio_seconds,e.seconds,p.name AS type,
        c.mp3 IS NOT NULL AS stored, {content.ENCRYPTED} AS encrypted,
        c.restricted,c.historical_reason,r.path,c.mp3,e.fields,
        (SELECT d.text FROM document d WHERE d.event_id=e.id AND d.part='transcript') AS joined_text
    FROM unnest(%(keys)s::text[],%(recordings)s::uuid[]) k(key,recording)
    JOIN recording r ON r.uid=k.recording
    CROSS JOIN LATERAL (SELECT * FROM event WHERE kind='call' AND uid=left(k.key,32)::uuid
        AND event_key=k.key AND recording_id=r.id OFFSET 0) e
    JOIN call c ON c.event_id=e.id LEFT JOIN protocol p ON p.id=e.protocol_id"""


async def _rows(conn: AsyncConnection, query: str, values: Row) -> list[Row]:
    async with conn.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(query.encode(), values)
        return await cursor.fetchall()


async def _places(conn: AsyncConnection, key: str, within: str) -> list[Row]:
    """Where the item is now. A key that it had before a better decoder moved it leads there too."""
    if found := (await ids.find(conn, key, within))["items"]:
        return found
    there = await refresh.existing(conn, "viewer.known_key", "viewer.item")
    if len(there) == 2:
        moved = await _rows(
            conn,
            """SELECT DISTINCT i.key,i.recording FROM (
                SELECT DISTINCT ON (key,recording) item FROM viewer.known_key
                WHERE left(key,length(%(key)s))=%(key)s
                    AND (%(within)s::uuid IS NULL OR recording=%(within)s)
                ORDER BY key,recording,link IS NOT NULL,link DESC) k
            JOIN viewer.item i ON i.id=k.item""",
            {"key": key, "within": ids.recording(within) if within else None},
        )
        for one in moved:
            found += (await ids.find(conn, one["key"], one["recording"].hex))["items"]
    if not found:
        raise Problem("no_item", "This item is not in the search copy any more.", 404)
    return found


def _audio(row: Row) -> str:
    if row["encrypted"]:
        return "encrypted"
    if row["type"] not in files.AUDIBLE:
        return "left_out"
    return "stored" if row["stored"] else "not_stored"


def _said(row: Row, readings: list[Row]) -> Row:
    """The transcript, or why there is none. One reading is enough, whatever the other models did."""
    empty = {"text": None, "model": None}
    if transcript_barred(row, row["type"]):
        return {"state": "not_possible", **empty}
    done = next((one for one in readings if one["state"] == "done"), None)
    if done or row["joined_text"]:
        if content.too_short(row):
            return {"state": "too_short", "text": content.SHORT_WARNING, "model": None}
        names_ = ("text", "model", "version", "segments")
        found = (
            {name: done[name] for name in names_} | transcript_metadata(row, done)
            if done
            else {"text": row["joined_text"], "model": None}
        )
        # The timed parts hold the same words, so they go together.
        if content.words(row, f"{found['text']} {found.get('segments')}") == content.STORED:
            found = {"text": content.STORED, "model": found["model"]}
        return {"state": "done", **found}
    for state in ("waiting", "no speech", "failed"):
        if one := next((one for one in readings if one["state"] == state), None):
            if state == "waiting":
                return {"state": state, **empty}
            return {
                "state": state.replace(" ", "_"), **empty,
                "model": one["model"], "version": one["version"], **transcript_metadata(row, one),
            }  # fmt: skip
    return {"state": "none" if row["stored"] and not readings else "not_possible", **empty}


async def _readings(conn: AsyncConnection, rows: list[Row]) -> dict[int, list[Row]]:
    found: dict[int, list[Row]] = {}
    if rows and await refresh.existing(conn, "radio.call_transcript"):
        for one in await _rows(conn, _HEARD, {"ids": [row["id"] for row in rows]}):
            found.setdefault(one["event_id"], []).append(one)
    return found


async def _card_transcripts(conn: AsyncConnection, cards: list[Row]) -> None:
    """Read quality for the call the card opens, not for the conversation or its preview."""
    if not cards:
        return
    rows = await _rows(
        conn,
        _CARD_CALLS,
        {
            "keys": [card["key"] for card in cards],
            "recordings": [ids.recording(card["recording"]) for card in cards],
        },
    )
    readings = await _readings(conn, rows)
    found = {}
    for row in rows:
        reading = _said(row, readings.get(row["id"], []))
        reading.pop("text")  # the card keeps its existing indexed preview
        if reading.get("segments") is not None:
            reading["segments"] = [
                {name: part.get(name) for name in ("start", "end", "confidence")}
                for part in reading["segments"]
            ]
        found[row["key"], row["recording"].hex] = reading
    for card in cards:
        if reading := found.get((card["key"], card["recording"])):
            card["transcript"] = reading


def _call(row: Row, uncertain: bool, readings: list[Row], named: dict[str, str]) -> Row:
    people = []
    for one in row["who"] or []:
        who = _public(one, scoped=True)
        network = who.get("network", "")
        people.append(
            (
                one["role"],
                who
                | {
                    "name": name_for(named, who["scheme"], who["value"], network),
                    "stored": stored_for(named, who["scheme"], who["value"], network),
                },
            )
        )
    speaker = next((who for role, who in people if role in _SENDER), None)
    if not speaker and row["speaker"]:
        speaker = {"id": None, "value": row["speaker"], "name": None}
    names_ = ("key", "copy_of", "seconds", "freq_hz", "type", "status", "slot", "colour")
    return {
        **{name: row[name] for name in (*names_, "receiver", "encrypted")},
        "protection": row["protection"],
        "header_only": bool(row["header_only"]),
        **({"key_source": row["key_source"]} if row["key_source"] is not None else {}),
        **content.call_access(row["fields"]),
        "recording": row["recording"].hex,
        "t": stamp(row["t"]),
        "title": row["title"] or title(row["type"]),
        "speaker": speaker,
        "to": next((who for role, who in people if role in ("group", "receiver")), None),
        "joined": {"gap": row["gap_seconds"], "uncertain": uncertain} if row["joined"] else None,
        "audio": _audio(row),
        "transcript": _said(row, readings),
    }


def _alternatives(rows: list[Row], calls: list[Row], readings: dict[int, list[Row]]) -> None:
    """Show an existing reading beside the original when most tunings agree on different words."""
    groups: dict[int, list[Row]] = {}
    said = {row["id"]: call["transcript"] for row, call in zip(rows, calls, strict=True)}
    versions = {(r["event_id"], r["model"]): r["version"] for rs in readings.values() for r in rs}
    for row in rows:
        if row["tunings"] >= 3:
            groups.setdefault(row["original"] or row["id"], []).append(row)
    for lead, group in groups.items():
        # A page can end in the middle of a transmission. Never vote on a partial set.
        if lead not in said or len(group) != group[0]["tunings"]:
            continue
        if len({r["recording"] for r in group}) != 1:
            continue
        if len({r["freq_hz"] for r in group}) != len(group):
            continue
        # A short fragment may count as a copy. Compare only whole turns with a common span.
        if any((r["audio_seconds"] or 0) < 1 for r in group):
            continue
        start = max(r["t"] for r in group)
        shared = min(r["audio_seconds"] - (start - r["t"]).total_seconds() for r in group)
        if shared < 0.9 * max(r["audio_seconds"] for r in group):
            continue
        # Only compare words already safe to show, from one version of one model.
        words = {r["id"]: said[r["id"]] for r in group}
        if any(not s["model"] or s["text"] in (None, content.STORED) for s in words.values()):
            continue
        if len({(s["model"], versions[i, s["model"]]) for i, s in words.items()}) != 1:
            continue
        keys = {
            i: tuple(
                re.findall(r"[^\W_]+(?:'[^\W_]+)*", s["text"].casefold().replace("\u2019", "'"))
            )
            for i, s in words.items()
        }
        [(best, count)] = Counter(keys.values()).most_common(1)
        if all(keys.values()) and best != keys[lead] and 2 * count > len(group):
            text = next(words[i]["text"] for i, key in keys.items() if key == best)
            original = next(r for r in group if r["id"] == lead)
            if content.words(original, text) != content.STORED:
                said[lead]["alternative"] = {"text": text, "agreeing": count, "tunings": len(group)}


async def _grouping(conn: AsyncConnection, group: Row, protocol: str | None) -> Row:
    """Why the calls are together. The limits are known only for the version that this code has."""
    limit = None
    if group["version"] == listen_conversations.VERSION:
        limit = listen_conversations.GAPS.get(protocol or "", _USUAL_LIMIT)
        if await refresh.existing(conn, "radio.conversation_limits"):
            own = await _rows(
                conn,
                "SELECT seconds FROM conversation_limits WHERE mode=%(mode)s",
                {"mode": protocol},
            )
            limit = own[0]["seconds"] if own else limit
    return {
        "reason": group["reason"],
        "uncertain": group["uncertain"],
        "version": group["version"],
        "limit_seconds": limit,
    }


async def conversation(
    conn: AsyncConnection,
    key: str,
    recording: UUID,
    side: str = "around",
    *,
    messages: str | None = None,
) -> Row:
    """The calls around this one, or those just before or after it. None if the item is no call."""
    [item] = await _rows(
        conn,
        """SELECT e.id,e.kind::text AS kind,p.name AS type FROM event e
        JOIN recording r ON r.id=e.recording_id LEFT JOIN protocol p ON p.id=e.protocol_id
        WHERE e.uid=left(%(key)s,32)::uuid AND e.event_key=%(key)s AND r.uid=%(recording)s""",
        {"key": key, "recording": recording},
    )
    if item["kind"] != "call":
        return {"kind": item["kind"], "calls": []}
    # A call that failed, or that was loaded since the last grouping, is in no conversation.
    membership = await conversations.membership(conn)
    group = membership.groups.get(item["id"])
    tables = {"radio.conversations", "radio.conversation_members"}
    if not group and await refresh.existing(conn, *tables) == tables:
        group = next(iter(await _rows(conn, _GROUP, {"id": item["id"]})), None)
    low, high = {"before": (-2 * HALF, -1), "after": (1, 2 * HALF)}.get(side, (-HALF, HALF))
    values = {"id": item["id"], "low": low, "high": high}
    if group:
        values["conversation"] = group["conversation"]
    line = (
        _LINE.replace("{playback}", await receptions.playback(conn, membership.relation))
        if group
        else _ALONE
    )
    rows = await _rows(conn, _CALLS.replace("{line}", line), values)
    readings = await _readings(conn, rows)
    named = await names(conn) if await refresh.existing(conn, "viewer.name") else {}
    uncertain = bool(group and group["uncertain"])
    calls = [_call(row, uncertain, readings.get(row["id"], []), named) for row in rows]
    channels = [channel_identities([call["type"]], call["freq_hz"]) for call in calls]
    talkgroups = [
        call["to"]["id"]
        if call["to"] and str(call["to"].get("scheme", "")).endswith("-group")
        else None
        for call in calls
    ]
    named_rows = await named_or_suggested(conn, channels, talkgroups)
    for call, (channel_name, suggestion) in zip(calls, named_rows, strict=True):
        call["channel_name"] = channel_name
        if suggestion:
            call["suggestion"] = suggestion
    for row, call in zip(rows, calls, strict=True):
        if row["id"] in membership.decisions:
            call["boundary"] = membership.decisions[row["id"]]
    _alternatives(rows, calls, readings)
    await voices.attach(conn, rows, calls, group)
    extra = (
        {}
        if messages is None
        else await during.messages(conn, membership.relation, group, item["id"], messages)
    )
    chosen = next(
        (call for row, call in zip(rows, calls, strict=True) if row["id"] == item["id"]), None
    )
    if chosen is None and calls:
        chosen = calls[0]
    header = (
        {
            "channel_name": chosen.get("channel_name"),
            **({"suggestion": chosen["suggestion"]} if chosen.get("suggestion") else {}),
        }
        if chosen is not None
        else {}
    )
    return {
        **extra,
        "kind": "call",
        **header,
        "grouping": await _grouping(conn, group, item["type"]) if group else None,
        "start": stamp(group["start"]) if group else None,
        "end": stamp(group["end"]) if group else None,
        "total": rows[0]["total"] if rows else 0,
        "copies": rows[0]["copies"] if rows else 0,
        "earlier": rows[0]["n"] - 1 if rows else 0,
        "later": rows[-1]["total"] - rows[-1]["n"] if rows else 0,
        "calls": calls,
    }


async def show(request: Request) -> JSONResponse:
    """Show the conversation of a call, in time order. "key" in the reply is that call's present key.

    A long one comes in parts. "earlier" and "later" say how many calls are left out, and "side",
    before or after, asks for the ones next to a call. With "q" and "filter" as for a search, "from"
    and "to" repeat the time range of that search. An item that is no call has no calls.
    Set messages=1 for checked, clear messages. Repeat the literal "during" query to see a
    matching message beyond the first 100 on the selected call.
    """
    key = ids.item(request.path_params["key"])
    include_messages = request.query_params.get("messages", "0")
    if include_messages not in ("0", "1"):
        raise Problem("bad_filter", "Use 0 or 1 for messages.")
    if "during" in request.query_params and include_messages != "1":
        raise Problem("bad_filter", "Set messages=1 to find a message during this call.")
    side = request.query_params.get("side", "around")
    if side not in ("around", "before", "after"):
        raise Problem("bad_side", "side is before or after.")
    start = end = None
    try:
        given, _ = _filter(request.query_params)
        start, end = given.start, given.end
    except Problem:
        pass  # the search itself says what is wrong with it. Here it only has no range
    async with _open(request) as conn:
        places = await _places(conn, key, request.query_params.get("recording", ""))
        if len(places) > 1:
            return JSONResponse({"several": True, "items": places})
        [place] = places
        messages = None
        if include_messages == "1":
            messages = during.words(request) if "during" in request.query_params else ""
        found = await conversation(
            conn, place["key"], ids.recording(place["recording"]), side, messages=messages
        )
    return JSONResponse(
        {
            "several": False,
            **place,
            "from": stamp(start) if start else None,
            "to": stamp(end) if end else None,
            **found,
        }
    )


async def _people(conn: AsyncConnection, *, groups: bool, text: str = "") -> list[Row]:
    """The busiest talkgroups or radios of all calls, or those with this number or name."""
    named = await names(conn)
    saved = [(ids.Identity.parse(who), name) for who, name in named.items()]
    called = [who for who, name in saved if text and text.lower() in name.lower()]
    plain = [one for one in called if not one.network]
    scoped = [one for one in called if one.network]
    exact = [one for one, _ in saved if one.network]
    rows = await _rows(
        conn,
        """WITH people AS (
            SELECT c.event_id,p.scheme,p.value,p.network,
                bool_or(x.role='group') AS is_group
            FROM call c JOIN event_party x ON x.event_id=c.event_id
            JOIN party p ON p.id=x.party_id
            WHERE %(text)s='' OR lower(p.value)=lower(%(text)s)
                OR ((p.scheme,p.value) IN (SELECT * FROM unnest(
                    %(schemes)s::text[],%(values)s::text[]))
                    AND NOT (p.scheme,p.value,p.network) IN (SELECT * FROM unnest(
                        %(exact_schemes)s::text[],%(exact_values)s::text[],
                        %(exact_networks)s::text[])))
                OR (p.scheme,p.value,p.network) IN (SELECT * FROM unnest(
                    %(scoped_schemes)s::text[],%(scoped_values)s::text[],
                    %(scoped_networks)s::text[]))
            GROUP BY 1,2,3,4)
        SELECT scheme,value,network,count(*)::bigint AS calls FROM people
        WHERE CASE WHEN %(groups)s THEN is_group ELSE NOT is_group END
        GROUP BY 1,2,3 ORDER BY calls DESC,1,2,3 LIMIT %(most)s""",
        {
            "groups": groups,
            "text": text,
            "schemes": [one.scheme for one in plain],
            "values": [one.value for one in plain],
            "exact_schemes": [one.scheme for one in exact],
            "exact_values": [one.value for one in exact],
            "exact_networks": [one.network for one in exact],
            "scoped_schemes": [one.scheme for one in scoped],
            "scoped_values": [one.value for one in scoped],
            "scoped_networks": [one.network for one in scoped],
            "most": _CHOICES,
        },
    )
    found = [_public(row, scoped=True) | row for row in rows]
    for one in found:
        network = one.get("network", "")
        one["name"] = name_for(named, one["scheme"], one["value"], network)
        one["stored"] = stored_for(named, one["scheme"], one["value"], network)
    return found


async def _filter_choices(conn: AsyncConnection) -> Row:
    """Receivers, tags and access codes that calls have, busiest first."""
    most = {"most": _CHOICES}
    receivers = await _rows(
        conn,
        """SELECT r.radio AS receiver,count(*)::bigint AS calls FROM radio.event e
        JOIN radio.recording r ON r.id=e.recording_id WHERE e.kind='call' AND r.radio<>''
        GROUP BY 1 ORDER BY 2 DESC,1 LIMIT %(most)s""",
        most,
    )
    tags = (
        await _rows(
            conn,
            """SELECT t.name AS tag,count(DISTINCT e.id)::bigint AS calls FROM viewer.item_tag t
            JOIN radio.recording r ON r.uid=t.recording
            JOIN radio.event e ON e.recording_id=r.id AND e.event_key=t.key AND e.kind='call'
            GROUP BY 1 ORDER BY 2 DESC,1 LIMIT %(most)s""",
            most,
        )
        if await refresh.existing(conn, "viewer.item_tag")
        else []
    )
    network = """coalesce(e.fields->>'network',e.fields#>>'{decoded,network}',
        e.fields->>'system',e.fields#>>'{decoded,system}',
        CASE WHEN coalesce(e.fields->>'mcc',e.fields#>>'{decoded,mcc}') IS NOT NULL
            AND coalesce(e.fields->>'mnc',e.fields#>>'{decoded,mnc}') IS NOT NULL
        THEN coalesce(e.fields->>'mcc',e.fields#>>'{decoded,mcc}')||':'||
            coalesce(e.fields->>'mnc',e.fields#>>'{decoded,mnc}') END)"""
    access: Row = {}
    for name, expr in (
        ("ran", "coalesce(e.fields->>'ran',e.fields#>>'{decoded,ran}')"),
        ("nac", "coalesce(e.fields->>'nac',e.fields#>>'{decoded,nac}')"),
        ("network", network),
    ):
        access[name] = await _rows(
            conn,
            f"""SELECT {expr} AS value,count(*)::bigint AS calls FROM radio.event e
            WHERE e.kind='call' AND {expr} IS NOT NULL AND {expr}<>''
            GROUP BY 1 ORDER BY 2 DESC,1 LIMIT %(most)s""",
            most,
        )
    return {"receivers": receivers, "tags": tags, "access": access}


async def choices(request: Request) -> JSONResponse:
    """List the types, talkgroups and radios of the calls, the busiest first.

    "talkgroup" or "radio" asks only for those with exactly this number, or with this in their name.
    """
    asked = request.query_params
    text = {name: asked.get(name, "").strip() for name in ("talkgroup", "radio")}
    if any("\0" in one or len(one) > 500 for one in text.values()):
        raise Problem("bad_filter", "This is not a number or name.")
    async with _open(request) as conn:
        found: Row = await refresh.status(conn, identities.STEP)
        if text["talkgroup"] or not text["radio"]:
            found["talkgroups"] = await _people(conn, groups=True, text=text["talkgroup"])
        if text["radio"] or not text["talkgroup"]:
            found["radios"] = await _people(conn, groups=False, text=text["radio"])
        if not any(text.values()):
            types = await _rows(
                conn,
                """SELECT protocol AS type,sum(events)::bigint AS calls FROM viewer_derived.channel
                WHERE kind='call' AND protocol<>'' GROUP BY 1 ORDER BY 2 DESC,1""",
                {},
            )
            found["types"] = [one | {"title": title(one["type"])} for one in types]
            found.update(await _filter_choices(conn))
    return JSONResponse(found)


async def show_page(request: Request) -> JSONResponse:
    """Find conversations in the requested order.

    By default the search is as for items. With "during", return one literal transcript or
    checked message hit per conversation instead of cards. Pass "next" as "offset" to continue.
    """
    params = request.query_params
    if "speech" in params:
        return await call_speech.page(request)
    given, read = _filter(params)
    if "messages" in params:
        raise Problem("bad_filter", "Use messages on an individual conversation, not the list.")
    if "during" in params:
        if "sort" in params:
            raise Problem("bad_sort", "Omit sort with during. Matches are always newest first.")
        if "after" in params:
            raise Problem("bad_filter", "Use offset instead of after with during.")
    elif "offset" in params:
        raise Problem("bad_filter", "Use after instead of offset for conversation cards.")
    async with _open(request) as conn:
        if "during" in params:
            return JSONResponse(await during.search(conn, given, request, _limit(request)))
        found = await conversations.page(
            conn,
            given,
            params.get("after"),
            _limit(request),
            sort=params.get("sort", "newest"),
        )
        await _card_transcripts(conn, found["items"])
    for one in found["items"]:
        one["title"] = one["title"] or title(one["type"])
    titles = {name: title(name) for name in given.types}
    return JSONResponse(
        {
            "read": read,
            "filter": given.json(),
            "titles": titles,
            "writable": bool(request.app.state.settings.edit_dsn),
            **found,
        }
    )


async def show_count(request: Request) -> JSONResponse:
    """Count the conversations with a call that fits. With "marker", as they were for that page."""
    if "speech" in request.query_params:
        return await call_speech.count(request)
    given, _ = _filter(request.query_params)
    async with _open(request) as conn:
        asked = request.query_params
        found = await conversations.count(
            conn, given, asked.get("after"), listed=asked.get("marker")
        )
    return JSONResponse(found)


async def show_arrivals(request: Request) -> JSONResponse:
    """Count the conversations that got a call that fits since a page. Give its "marker"."""
    if "speech" in request.query_params:
        return await call_speech.count(request, arrivals=True)
    given, _ = _filter(request.query_params)
    async with _open(request) as conn:
        asked = request.query_params.get("marker", "")
        return JSONResponse(await conversations.arrivals(conn, given, asked))


async def freeze(request: Request) -> JSONResponse:
    """Freeze every call of the conversations that fit into a fixed list, without the copies."""
    asked = await body(request)
    if "speech" in asked:
        return await call_speech.freeze(request, asked)
    return await frozen(request, conversations.freeze)


routes = [
    Route("/calls/conversations", show_page),
    Route("/calls/conversations/count", show_count),
    Route("/calls/conversations/arrivals", show_arrivals),
    Route("/calls/conversations/freeze", freeze, methods=["POST"]),
    Route("/items/{key}/conversation", show),
    Route("/calls/choices", choices),
]
