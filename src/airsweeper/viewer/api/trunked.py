"""Trunked activity, counted from the same filter and marker as the frame and timeline pages."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from airsweeper.viewer import content, paging, refresh
from airsweeper.viewer.api import calls, trunked_sites
from airsweeper.viewer.api.summary import _name, _open, _rows
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.ids import Identity
from airsweeper.viewer.paging import stamp
from airsweeper.viewer.query.filter import Filter, Who
from airsweeper.viewer.query.match import (
    Match,
    Person,
    Term,
    channel_identities,
    named_or_suggested,
)
from airsweeper.viewer.query.walk import FIRST, Clock, Place, walk
from airsweeper.viewer.refresh import trunked as hours
from airsweeper.viewer.refresh.trunked import field as _field

# Only structural signalling metadata is queried. Text, bytes and arbitrary decoder fields all
# stay with item detail, including when a particular frame is encrypted or otherwise withheld.
_CALL_COLOUR: LiteralString = "(SELECT colour::text FROM call WHERE event_id=e.id)"
_FRAME: LiteralString = "coalesce(nullif(e.frame_type,''),'Unspecified')"
_META: dict[LiteralString, LiteralString] = {
    "network": f"""coalesce({_field("network")},{_field("system")},
        {_field("mcc")}||':'||{_field("mnc")},{_field("ran")},{_field("nac")})""",
    "site": f"coalesce({_field('site')},{_field('location_area')},{_field('site_code')})",
    "protection": f"""CASE WHEN e.encrypted OR 'true' IN ({_field("protected")},
        {_field("air_interface_encryption")},{_field("protected_voice")}) THEN 'true' ELSE 'false' END""",
    "slot": hours.slot(False),
    "opcode": f"coalesce({_field('opcode')},{_field('command')},{_field('function')})",
    "service": f"coalesce({_field('service')},{_field('service_class')},{_field('service_options')})",
    "colour": f"coalesce({_CALL_COLOUR},{_field('colour')},{_field('colour_code')})",
    "manufacturer": _field("manufacturer"),
    "grant": hours.grant(False),
    "activity": hours.activity(False),
    "frame": _FRAME,
    "kind": "e.kind::text",
}
_CODES = frozenset({"slot", "colour", "opcode", "manufacturer"})


def _parties(monthly: bool) -> LiteralString:
    return f"""(SELECT jsonb_agg(a ORDER BY role,scheme,value,network) FROM (
        SELECT p.scheme,p.value,p.network,CASE WHEN x.role='address' AND {hours.receive(monthly)}
            THEN 'destination' ELSE x.role END AS role
        FROM event_party x JOIN party p ON p.id=x.party_id
        WHERE x.event_id=e.id AND {hours.WHO}) a)"""


def _control_filter(name: LiteralString, value: str, field: LiteralString) -> LiteralString:
    """Compare native frame values, falling back only where no value was projected."""
    native = "::text"
    if name in _CODES:
        if not (value.isascii() and value.isdigit() and len(value) <= 5 and int(value) <= 32767):
            return f"({field})=%({name})s"
        native = "::text::smallint"
    indexed = f'''EXISTS(SELECT FROM radio.frame f WHERE e.kind='frame' AND f.t=e.t
        AND f.id=e.id AND f."{name}"=%({name})s{native})'''
    return f"({indexed} OR ({hours.control(name, True)} IS NULL AND ({field})=%({name})s::text))"


_ID_FILTERS: dict[LiteralString, LiteralString] = {
    "group": hours.GROUP, "radio": hours.RADIO, "sender": hours.RADIO, "recipient": hours.WHO,
}  # fmt: skip
_VIEWS = (
    "overview",
    "channels",
    "groups",
    "pairs",
    "handsets",
    "frames",
    "timeline",
    "affiliations",
)


def _time(text: str) -> datetime:
    try:
        value = datetime.fromisoformat(text.replace(" ", "+"))
        if value.tzinfo is not None:
            return value.astimezone(UTC)
    except ValueError, OverflowError:
        pass
    raise Problem("bad_time", "Times must include a time zone.")


def _number(text: str, digits: int) -> int:
    if not (text.isascii() and text.isdigit() and len(text) <= digits):
        raise Problem("bad_number", "Use a whole number for frequency in hertz or page size.")
    return int(text)


def _scope(
    request: Request,
    *,
    frames: bool = False,
    hourly: bool = False,
    linked: str | None = None,
    monthly: bool = False,
) -> tuple[LiteralString, dict[str, Any]]:
    asked = request.query_params
    controls = {"view", "after", "marker", "limit", "all", "before", "through"}
    if request.url.path.endswith("/summary"):
        controls.add("sort")
    names = {"system", "freq", "from", "to", "talkgroup", *_META, *_ID_FILTERS}
    for name in asked:
        if name not in controls | names or len(asked.getlist(name)) > 1:
            raise Problem("bad_filter", "Choose only one value for each known filter.")
        if "\0" in asked[name] or len(asked[name]) > 500:
            raise Problem("bad_filter", "Use a shorter filter without control characters.")
    values: dict[str, Any] = {}
    conditions: list[LiteralString] = [
        "e.protocol_id IN (SELECT id FROM protocol WHERE name=ANY(%(protocols)s))",
        "e.kind='frame'" if frames else "e.kind IN ('frame','call','message')",
    ]
    system = asked.get("system")
    if system and system not in hours.SYSTEMS:
        raise Problem("bad_filter", "Choose a system from the list.")
    values["protocols"] = list(hours.SYSTEMS[system]) if system else list(hours.PROTOCOLS)
    for name, test in (("from", "e.t>=%(from)s"), ("to", "e.t<%(to)s")):
        if text := asked.get(name):
            values[name] = _time(text)
            if not hourly:
                conditions.append(test)
    if "from" in values and "to" in values and values["from"] >= values["to"]:
        raise Problem("bad_time", "From must be before the end of the time range.")
    # A drill-down keeps both edges of the ranked section. An event time alone would
    # lose or repeat the other items on the same tick. "after" pages inside the section.
    for name in ("before", "through"):
        if text := asked.get(name):
            edge = paging._open(text)
            if not (marker := asked.get("marker")) or paging._open(marker).marker != edge.marker:
                raise Problem("bad_filter", "Continue from the same list.")
            values[name] = edge.t
            values[f"{name}_uid"] = edge.uid
            values[f"{name}_rec"] = edge.recording
    if freq := asked.get("freq"):
        values["freq"] = _number(freq, 13)
        conditions.append("e.freq_hz=%(freq)s")
    for name, field in _META.items():
        if text := asked.get(name):
            values[name] = text
            if name == "grant":
                if text not in ("true", "false"):
                    raise Problem("bad_filter", "Choose true or false for Grant.")
                conditions.append(f"e.kind='frame' AND {hours.grant(monthly)}=%(grant)s::boolean")
            elif hourly and name in ("slot", "activity"):
                conditions.append(f"e.{name}=%({name})s")
            elif name == "activity":
                conditions.append(f"({hours.activity(monthly)})=%(activity)s")
            elif name == "protection" and text in content.TIERS:
                conditions.append(f"({content.PROTECTION})=%(protection)s")
            elif monthly and (name in _CODES or name == "service"):
                conditions.append(_control_filter(name, text, field))
            else:
                conditions.append(f"({field})=%({name})s")
    # A typed talkgroup value can span protocols. A card can supply the full ID instead.
    group = asked.get("group")
    if talkgroup := asked.get("talkgroup"):
        if group:
            raise Problem("bad_filter", "Choose either group or talkgroup.")
        if ":" in talkgroup:
            group = talkgroup
        else:
            values["talkgroup"] = talkgroup
            lookup = "viewer_derived.identity" if hourly else "party"
            groups = f"SELECT p.id FROM {lookup} p WHERE p.value=%(talkgroup)s AND {hours.GROUP}"
            conditions.append(
                f"e.who && ARRAY({groups})"
                if hourly
                else f"EXISTS(SELECT FROM event_party x WHERE x.event_id=e.id AND x.party_id IN ({groups}) OFFSET 0)"
            )
    pair: list[LiteralString] = []
    for name, schemes in _ID_FILTERS.items():
        if identity := (group if name == "group" else asked.get(name)):
            who = Identity.parse(identity)
            values[f"{name}_scheme"], values[f"{name}_value"] = who.scheme, who.value
            values[f"{name}_network"] = who.network
            lookup = "viewer_derived.identity" if hourly else "party"
            person = f"""SELECT p.id FROM {lookup} p WHERE p.scheme=%({name}_scheme)s
                AND p.value=%({name}_value)s
                AND (%({name}_network)s='' OR p.network=%({name}_network)s) AND {schemes}"""
            if name in ("sender", "recipient"):
                pair.append(f"{name} IN ({person})")
            elif hourly:
                conditions.append(f"ARRAY({person}) && e.who")
            elif name != linked:
                conditions.append(
                    f"EXISTS(SELECT FROM event_party x WHERE x.event_id=e.id AND x.party_id IN ({person}) OFFSET 0)"
                )
    values["public"] = not any(values.get(f"{name}_network") for name in _ID_FILTERS)
    if pair:
        directed = " AND ".join(pair)
        direction: LiteralString = "sender<>recipient"
        if len(pair) == 1 and "recipient_scheme" in values:
            grant = "e.activity='grant'" if hourly else hours.grant(monthly)
            direction = f"({direction} OR (sender IS NULL AND {hours.SMARTNET} AND {grant}))"
        conditions.append(
            f"({direction} AND {directed})"
            if hourly
            else f"EXISTS(SELECT FROM ({hours.people(monthly, scoped=not values['public'])}) pair WHERE {direction} AND {directed})"
        )
    return " AND ".join(conditions), values


def _matching(
    where: LiteralString, values: dict[str, Any], *, candidate: LiteralString | None = None
) -> LiteralString:
    # Rank the matching tunings before cutting a section out of the list.
    chosen = hours.one(where, candidate=candidate)
    for name, comparison in (("before", "<"), ("through", ">=")):
        if name in values:
            chosen += (
                f" AND (e.t,e.uid,r.uid){comparison}(%({name})s,%({name}_uid)s,%({name}_rec)s)"
            )
    return chosen


def _frame_timeout(request: Request, code: str, status: int) -> Problem | None:
    route = request.url.path.rsplit("/", 1)[-1]
    if route == "sites":
        return Problem(
            code, "Sites & Neighbours took too long. Try again from here.", status, retry=True
        )
    default = "overview" if route == "summary" else "frames"
    if request.query_params.get("view", default) != "frames":
        return None
    section = {"items": "list", "summary": "count", "arrivals": "arrival check"}[route]
    return Problem(
        code, f"Frames {section} took too long. Try again from here.", status, retry=True
    )


@asynccontextmanager
async def _read(request: Request) -> AsyncGenerator[AsyncConnection]:
    try:
        async with _open(request) as conn:
            await conn.execute("SET LOCAL jit=off")
            yield conn
    except errors.QueryCanceled as exc:
        if problem := _frame_timeout(request, "too_slow", 504):
            raise problem from exc
        raise


def _person(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(Identity(row["scheme"], row["value"], row.get("network") or "")),
        "value": row["value"],
    }


_SIGNALLING = (
    ("opcode", "Opcode"),
    ("service", "Service"),
    ("colour", "Colour"),
    ("network", "Network"),
    ("site", "Site"),
    ("manufacturer", "Manufacturer"),
)


def _signalling(row: dict[str, Any]) -> None:
    """Normalise structural signalling fields and summarise them for the row.

    Only names in content.FIELDS are used, so encrypted frames keep the same
    allowed signalling detail as clear ones and never include payload text.
    """
    parts: list[str] = []
    for name, title in _SIGNALLING:
        value = row.get(name)
        text = value.strip() if isinstance(value, str) else None
        row[name] = text or None
        if text:
            parts.append(f"{title} {text}")
    if row["activity"] == "grant":
        if row["grant_channel"] is not None:
            parts.append(f"Channel {row['grant_channel']}")
        if row["grant_slot"] is not None:
            parts.append(f"Slot {row['grant_slot']}")
    row["detail"] = " · ".join(parts) or None


async def _window(
    conn: AsyncConnection,
    request: Request,
    where: LiteralString,
    values: dict[str, Any],
    limit: int,
    view: str,
    *,
    monthly: bool = False,
) -> dict[str, Any]:
    """Use the search time and identity indexes before joining parties or decoding activity.

    A sparse search can run out of time before filling a page. Continue where the walk
    stopped, even if it found no matches. The marker freezes imports, not event times.
    """
    after = request.query_params.get("after") or request.query_params.get("before")
    marker = request.query_params.get("marker")
    start = paging._open(after) if after else None
    if marker:
        number = paging._open(marker).marker
        if start and start.marker != number:
            raise Problem("bad_filter", "Continue from the same list.")
    elif start:
        number = start.marker
    else:
        number = await paging.last_id(conn)
    floor = max((values[key] for key in ("from", "through") if key in values), default=None)
    given = Filter(start=floor, end=values.get("to"), routine=True)
    match = Match(
        given, number, {**values, "marker": number}, lookup_recording=view in ("frames", "sites")
    )
    candidate: LiteralString | None = None
    # Every matching event must have this link. Prefer a handset to a potentially busy
    # group. The full predicate still checks roles, ambiguous directions and other filters.
    for key in ("radio", "sender", "recipient", "group"):
        if scheme := values.get(f"{key}_scheme"):
            value = values[f"{key}_value"]
            parties = await _rows(
                conn,
                f"""SELECT p.id FROM party p WHERE p.scheme=%(scheme)s AND p.value=%(value)s
                AND (%(network)s='' OR p.network=%(network)s) AND {_ID_FILTERS[key]}""",
                {"scheme": scheme, "value": value, "network": values.get(f"{key}_network", "")},
            )
            if parties:
                people = [Person(row["id"], None, scheme, value, None) for row in parties]
                match.terms.append(Term(Who(id=people[0].id), people))
                # The party index proves membership for this candidate, not for
                # competing tunings. Directional filters still need both roles.
                if key in ("radio", "group") and view != "sites":
                    indexed, _ = _scope(
                        request, frames=view == "frames", linked=key, monthly=monthly
                    )
                    candidate = f"e.id<=%(marker)s AND ({indexed})"
            else:
                match.nothing = True
            break
    match.add(_matching(f"e.id<=%(marker)s AND ({where})", values, candidate=candidate))
    place = Place(start.t, start.uid, start.recording) if start else None
    # Leave time in the first second for ranking or fetching item detail.
    clock = Clock(0.65)
    want = limit + 1
    batch = want
    stretch = FIRST if limit == paging.COUNTED else timedelta(seconds=10)
    if view == "frames" and not match.terms:
        batch = min(want, 2000)
        if limit == paging.COUNTED:
            # A full sort ranks the entire span before LIMIT. Even a quarter of an
            # hour can cover the same burst on retry. Secure a cursor in the first
            # second, then let the walk expand through quieter stretches.
            stretch = timedelta(seconds=1)
    found = await walk(conn, match, place, batch, clock, stretch)
    rows, edge = found.rows, found.place
    if edge and len(rows) == batch < want and clock.left > 0.05:
        rest = await walk(conn, match, edge, want - batch, clock, found.stretch)
        rows.extend(rest.rows)
        edge = rest.place
    if len(rows) > limit:
        rows = rows[:limit]
        edge = rows[-1].place
    if edge and edge == place:
        if problem := _frame_timeout(request, "too_busy", 503):
            raise problem
        raise Problem("too_busy", "Could not search further. Choose a shorter time range.", 503)
    values["ids"] = [row.event for row in rows]
    return {
        "after": paging._seal(paging._Place(number, *edge)) if edge else None,
        "marker": paging._seal(paging._Place(number)),
        "searched_back_to": stamp(edge.t) if edge else None,
    }


# Index lookups only, even for a densely populated window. Do not let the planner turn a
# bounded list into a scan of every event when estimating the cost of the subsequent joins.
_SELECTED: LiteralString = """unnest(%(ids)s::bigint[]) ids(id) CROSS JOIN LATERAL
    (SELECT * FROM event WHERE id=ids.id OFFSET 0) e"""


async def _playback(conn: AsyncConnection, rows: list[dict[str, Any]]) -> None:
    """Read only calls on this page. Keep file names and full documents out of the reply."""
    by_id = {row.pop("call_id"): row for row in rows}
    by_id.pop(None, None)
    if not by_id:
        return
    details = await _rows(
        conn,
        f"""SELECT e.id,e.seconds,c.audio_seconds,p.name AS type,c.mp3 IS NOT NULL AS stored,
            {content.ENCRYPTED} AS encrypted,{content.protection_sql(content.ENCRYPTED)} AS protection,
            {content.header_only_sql(content.ENCRYPTED)} AS header_only,{content.KEY_SOURCE} AS key_source,
            r.path,c.mp3,e.fields,d.text AS joined_text,
            c.restricted,c.historical_reason
        FROM event e JOIN call c ON c.event_id=e.id JOIN recording r ON r.id=e.recording_id
        JOIN protocol p ON p.id=e.protocol_id
        LEFT JOIN document d ON d.event_id=e.id AND d.part='transcript'
        WHERE e.id=ANY(%(ids)s)""",
        {"ids": list(by_id)},
    )
    for detail in details:
        row = by_id[detail["id"]]
        row["encrypted"] = detail["encrypted"]
        row["protection"] = detail["protection"]
        row["header_only"] = bool(detail["header_only"])
        if detail["key_source"] is not None:
            row["key_source"] = detail["key_source"]
        else:
            row.pop("key_source", None)
        row["audio"] = calls._audio(detail)
        text = calls._said(detail, [])["text"]
        row["snippet"] = text[:160] if text else None


async def _grant_links(conn: AsyncConnection, rows: list[dict[str, Any]], monthly: bool) -> None:
    """Suggest a call only for an unambiguous directed grant within one recording.

    Logical channel numbers are not frequencies. Use the candidate call's observed
    frequency, never a conversion from the control channel or a band plan.
    """
    grants = {}
    for row in rows:
        event = row.pop("event_id")
        row["possible_call"] = None
        if row["activity"] == "grant" and len(row["to"]) == len(row["from"]) == 1:
            grants[event] = row
    if not grants:
        return
    candidates = await _rows(
        conn,
        f"""WITH wanted AS (
            SELECT e.id,e.recording_id,e.t,{_field("grant_slot")} AS slot,parties.*
            FROM {_SELECTED} CROSS JOIN LATERAL ({hours.people(monthly)}) parties)
        SELECT g.id,min(c.event_key) AS key,min(c.freq_hz) AS freq_hz
        FROM wanted g JOIN party p ON p.id=g.recipient
        CROSS JOIN LATERAL (
            SELECT e.event_key,e.freq_hz FROM event e
            CROSS JOIN LATERAL ({hours.people(monthly)}) parties
            WHERE e.kind='call' AND e.recording_id=g.recording_id AND e.t>=g.t
            AND e.t<=g.t+interval '2 seconds' AND parties.sender=g.sender
            AND parties.recipient=g.recipient AND (g.slot IS NULL OR {hours.slot(False)}=g.slot)
            LIMIT 2) c
        WHERE {hours.GROUP} GROUP BY g.id HAVING count(*)=1""",
        {"ids": list(grants)},
    )
    for candidate in candidates:
        grants[candidate.pop("id")]["possible_call"] = candidate


async def _channel_names(conn: AsyncConnection, rows: list[dict[str, Any]]) -> None:
    """Add the saved channel name, protocol and top open suggestion to channel rows."""
    prepared: list[tuple[list[str], str | None, str]] = []
    for row in rows:
        hz, system = row.get("freq_hz"), row.get("system")
        protocols = hours.SYSTEMS.get(system, ()) if system else ()
        if hz is None or not protocols:
            prepared.append(([], None, ""))
            continue
        who = row.get("who") if isinstance(row.get("who"), dict) else None
        talkgroup = (
            who.get("id")
            if who and str(who.get("id", "")).split(":")[0].endswith("-group")
            else None
        )
        prepared.append((channel_identities(protocols, hz), talkgroup, protocols[0]))
    found = await named_or_suggested(
        conn, [one[0] for one in prepared], [one[1] for one in prepared]
    )
    for row, (channels, _, protocol), (channel_name, suggestion) in zip(
        rows, prepared, found, strict=True
    ):
        if not channels:
            continue
        row["protocol"] = protocol
        row["channel_name"] = channel_name
        if suggestion:
            row["suggestion"] = suggestion


async def items(request: Request) -> JSONResponse:
    """Page through frames or a timeline, keeping the list still across new loads."""
    frames = request.query_params.get("view", "frames")
    if frames not in ("frames", "timeline"):
        raise Problem("bad_filter", "Choose frames or a timeline.")
    size = _number(request.query_params.get("limit", "40"), 3)
    if not 1 <= size <= 100:
        raise Problem("bad_number", "A page can hold between 1 and 100 items.")
    async with _read(request) as conn:
        monthly = await paging.monthly(conn)
        where, values = _scope(request, frames=frames == "frames", monthly=monthly)
        page = await _window(conn, request, where, values, size, frames, monthly=monthly)
        rows = await _rows(
            conn,
            f"""SELECT e.event_key AS key,r.uid AS recording,e.t,
            (SELECT name FROM protocol WHERE id=e.protocol_id) AS protocol,
            e.kind::text AS kind,e.freq_hz,e.frame_type,e.encrypted,
            {content.PROTECTION} AS protection,{content.HEADER_ONLY} AS header_only,
            {content.KEY_SOURCE} AS key_source,{hours.slot(monthly)} AS slot,
            {hours.activity(monthly)} AS activity,{_parties(monthly)} AS people,
            e.id AS event_id,CASE WHEN e.kind='call' THEN e.id END AS call_id,e.seconds,
            coalesce({_field("channel")},{_field("rf_channel")}) AS grant_channel,
            {_field("grant_slot")} AS grant_slot,
            {_META["opcode"]} AS opcode,{_META["service"]} AS service,
            {_META["colour"]} AS colour,{_META["network"]} AS network,
            {_META["site"]} AS site,{_META["manufacturer"]} AS manufacturer,
            coalesce({_field("opcode")},{_field("function")}) AS opcode_allowed,
            coalesce({_field("service")},{_field("service_options")}) AS service_allowed,
            coalesce({_field("site")},{_field("location_area")}) AS site_allowed,
            ({content.MARKED}) AS protected
            FROM {_SELECTED}
            JOIN recording r ON r.id=e.recording_id ORDER BY e.t DESC,e.uid DESC,r.uid DESC""",
            values,
        )
        people = []
        for row in rows:
            row.update(audio=None, snippet=None)
            for field in ("grant_channel", "grant_slot"):
                value = row[field] or ""
                row[field] = (
                    int(value)
                    if row["activity"] == "grant"
                    and value.isascii()
                    and value.isdigit()
                    and len(value) <= 10
                    else None
                )
            if row.pop("protected"):
                for name in ("opcode", "service", "site"):
                    row[name] = row.pop(f"{name}_allowed")
            else:
                for name in ("opcode", "service", "site"):
                    row.pop(f"{name}_allowed")
            _signalling(row)
            row["recording"] = row["recording"].hex
            roles = row.pop("people") or []
            if values.get("public"):
                roles = [{**person, "network": ""} for person in roles]
            protocol = row.pop("protocol")
            row["protocol"] = protocol
            row["system"] = hours.PROTOCOLS[protocol]
            for name, needed in (
                ("from", ("sender", "source")),
                ("to", ("receiver", "destination", "group")),
            ):
                found = {p["id"]: p for p in (_person(p) for p in roles if p["role"] in needed)}
                row[name] = [found[key] for key in sorted(found)]
                people.extend(row[name])
        channels = [channel_identities([row["protocol"]], row["freq_hz"]) for row in rows]
        talkgroups = [
            next(
                (
                    person["id"]
                    for person in row["to"]
                    if str(person["id"]).split(":")[0].endswith("-group")
                ),
                None,
            )
            for row in rows
        ]
        found = await named_or_suggested(conn, channels, talkgroups)
        for row, (channel_name, suggestion) in zip(rows, found, strict=True):
            row["channel_name"] = channel_name
            if suggestion:
                row["suggestion"] = suggestion
        await _grant_links(conn, rows, monthly)
        await _playback(conn, rows)
        await _name(conn, people)
        later = {"count": 0, "state": "exact"}
        if request.query_params.get("after") or request.query_params.get("marker"):
            later = await paging.arrivals(
                conn, page["marker"], where=_matching(where, values), params=values
            )
    return JSONResponse({**page, "items": rows, "arrivals": later})


def _current(values: dict[str, Any]) -> LiteralString:
    if values["skipped"]:
        return "e.recording NOT IN (SELECT unnest(%(skipped)s::uuid[]))"
    return "true"


async def _stale_channel_totals(conn: AsyncConnection) -> bool:
    """Older rows predate per-protection channel totals; fall back to the hourly walk."""
    cursor = await conn.execute(
        "SELECT EXISTS(SELECT 1 FROM viewer_derived.trunked_total "
        "WHERE projection='channel' AND encrypted IS NULL)"
    )
    row = await cursor.fetchone()
    return bool(row and row[0])


def _totals(view: str, values: dict[str, Any]) -> LiteralString:
    """Choose the compact projection for a read with no filters."""
    table = (
        "(SELECT recording,freq_hz,system,kind,n,first_t,last_t,encrypted "
        "FROM viewer_derived.trunked_total WHERE projection='channel')"
    )
    if view in ("groups", "handsets"):
        table = "trunked_party"
    elif view in ("pairs", "affiliations"):
        table = "trunked_pair"
    elif view in ("frames", "timeline"):
        table = "trunked_activity"
    frames = "AND kind='frame'" if view == "frames" else ""
    return (
        f"WITH scoped AS (SELECT * FROM {table} e WHERE {_current(values)} {frames})"
        if view == "channels"
        else f"WITH scoped AS (SELECT * FROM viewer_derived.{table} e WHERE {_current(values)} {frames})"
    )


_COUNT: LiteralString = "sum(n)::bigint AS events,min(e.first_t) AS first,max(e.last_t) AS last"
_ACTIVITY: LiteralString = f"""{_COUNT},
    coalesce(sum(n) FILTER (WHERE kind='frame'),0)::bigint AS frames,
    coalesce(sum(n) FILTER (WHERE kind='call'),0)::bigint AS calls"""
_PERSON_ACTIVITY: LiteralString = f"""{_ACTIVITY},
    coalesce(sum(n) FILTER (WHERE encrypted),0)::bigint AS encrypted"""
_CLEAR_CALLS: LiteralString = (
    "coalesce(sum(n) FILTER (WHERE kind='call' AND NOT encrypted),0)::bigint AS clear_calls"
)

_RANK_SORT: dict[str, tuple[str, ...]] = {
    "overview": ("events", "calls", "last"),
    "channels": ("events", "calls", "clear_calls", "first", "last", "freq", "frames", "system"),
    "groups": ("events", "calls", "clear_calls", "first", "last", "freq", "frames", "system"),
    "handsets": ("events", "calls", "clear_calls", "first", "last", "unit"),
    "pairs": ("events", "first", "last", "sender", "recipient", "kind"),
    "affiliations": ("last", "unit", "group"),
}
_SORT_FIELDS: dict[str, tuple[LiteralString, ...]] = {
    "events": ("events",), "calls": ("calls",), "clear_calls": ("clear_calls",),
    "first": ("first",), "last": ("last",), "freq": ("freq_hz",), "frames": ("frames",),
    "system": ("system",), "kind": ("kind",), "unit": ("scheme", "value"),
    "sender": ("scheme", "value"), "recipient": ("to_scheme", "to_value"),
    "group": ("scheme", "value"),
}  # fmt: skip


def _order(view: str, sort: str) -> LiteralString:
    choice = sort or ("-last" if view == "affiliations" else "-events")
    by = choice.removeprefix("-")
    if by not in _RANK_SORT.get(view, ()):
        raise Problem("bad_sort", "Choose a sort order available for this ranking.")
    fields = (
        ("unit_scheme", "unit_value")
        if view == "affiliations" and by == "unit"
        else _SORT_FIELDS[by]
    )
    direction = "DESC" if choice.startswith("-") else "ASC"
    return ",".join(f"{field} {direction}" for field in fields)


def _lookup(values: dict[str, Any]) -> LiteralString:
    # Only stored results have the skipped-recording mask. Live walks still
    # use the source party numbers and work without the derived schema.
    return "viewer_derived.identity" if "skipped" in values else "party"


async def _overview(
    conn: AsyncConnection, scope: LiteralString | None, values: dict[str, Any], order: LiteralString
) -> dict[str, Any]:
    """Share filtered hours or selected events, and count each archive projection once."""
    if scope:
        channels = "scoped e"
        if values.get("public"):
            if _lookup(values) == "party":
                people = """scoped e CROSS JOIN LATERAL (
                    SELECT DISTINCT ON (i.scheme,i.value) i.id AS party_id
                    FROM unnest(e.who) x(party_id)
                    JOIN party i ON i.id=x.party_id
                    ORDER BY i.scheme,i.value,i.id) x"""
            else:
                people = """scoped e CROSS JOIN LATERAL (
                    SELECT DISTINCT coalesce(u.id,i.id) AS party_id
                    FROM unnest(e.who) x(party_id)
                    JOIN viewer_derived.identity i ON i.id=x.party_id
                    LEFT JOIN viewer_derived.identity u ON u.scheme=i.scheme AND u.value=i.value
                        AND u.network='') x"""
        else:
            people = "scoped e CROSS JOIN LATERAL unnest(e.who) x(party_id)"
    else:
        scope = f"""WITH totals AS MATERIALIZED (
            SELECT * FROM viewer_derived.trunked_total e WHERE {_current(values)}
            AND projection IN ('channel','party'))"""
        channels = "(SELECT * FROM totals WHERE projection='channel') e"
        people = "(SELECT * FROM totals WHERE projection='party') e"
    # Count systems on the grouped channels, before limiting the list. A party
    # join here would multiply frames with several identities and lose anonymous ones.
    rows = await _rows(
        conn,
        f"""{scope}, channels AS (
            SELECT freq_hz,system,{_ACTIVITY},{_CLEAR_CALLS} FROM {channels} GROUP BY 1,2),
        people AS (
            SELECT CASE WHEN {hours.GROUP} THEN 'groups' ELSE 'handsets' END AS part,
                p.scheme,p.value,CASE WHEN %(public)s THEN '' ELSE p.network END AS network,
                {_PERSON_ACTIVITY} FROM {people} JOIN {_lookup(values)} p ON p.id=party_id
            WHERE {hours.WHO} GROUP BY 1,2,3,4),
        ranked AS (
            SELECT *,count(*) OVER (PARTITION BY part) AS total,
                row_number() OVER (PARTITION BY part ORDER BY {order},scheme,value,network) AS pos
            FROM people)
        (SELECT 'channels' AS part,freq_hz,system,events,first,last,frames,calls,clear_calls,
            NULL::text AS scheme,NULL::text AS value,NULL::text AS network,NULL::bigint AS encrypted,
            count(*) OVER () AS total,sum(events) OVER ()::bigint AS all_events,
            sum(frames) OVER ()::bigint AS all_frames,(SELECT count(DISTINCT system) FROM channels) AS systems
            FROM channels ORDER BY {order},freq_hz,system LIMIT %(most)s)
        UNION ALL
        SELECT part,NULL,NULL,events,first,last,frames,calls,NULL::bigint AS clear_calls,
            scheme,value,network,encrypted,total,NULL,NULL,NULL
        FROM ranked WHERE pos<=%(most)s
        ORDER BY part,{order},freq_hz,system,scheme,value,network""",
        values,
    )
    result: dict[str, Any] = {"events": 0, "frames": 0, "systems": 0}
    for part in ("channels", "groups", "handsets"):
        result[part] = {"rows": [], "total": 0}
    shown = []
    for row in rows:
        part = row["part"]
        result[part]["total"] = row["total"]
        item = {key: row[key] for key in ("events", "first", "last", "frames", "calls")}
        if part == "channels":
            result.update(
                events=row["all_events"], frames=row["all_frames"], systems=row["systems"]
            )
            item.update(
                freq_hz=row["freq_hz"], system=row["system"], clear_calls=row["clear_calls"]
            )
        else:
            item.update(who=_person(row), encrypted=row["encrypted"])
            shown.append(item["who"])
        result[part]["rows"].append(item)
    await _channel_names(conn, result["channels"]["rows"])
    await _name(conn, shown)
    return result


def _person_rank(
    scoped: LiteralString,
    values: dict[str, Any],
    view: str,
    order: LiteralString,
    *,
    expanded: bool,
    detailed: bool,
) -> LiteralString:
    schemes = hours.GROUP if view == "groups" else hours.RADIO
    if expanded and values.get("public"):
        source = f"""scoped e CROSS JOIN LATERAL (
            SELECT DISTINCT p.scheme,p.value,''::text AS network
            FROM unnest(e.who) x(party_id)
            JOIN {_lookup(values)} p ON p.id=x.party_id
            WHERE {schemes}) p"""
    else:
        people = "CROSS JOIN LATERAL unnest(e.who) x(party_id)" if expanded else ""
        source = f"scoped e {people} JOIN {_lookup(values)} p ON p.id=party_id WHERE {schemes}"
    if view == "groups" and detailed:
        # Report an observed channel and its system, preferring voice traffic to
        # other activity. Keep exact frequencies and break ties the same way on
        # live rows and saved hours. Counts still include every channel used.
        primary = "ORDER BY calls DESC,events DESC,freq_hz,system"
        return f"""{scoped}, tuned AS (
            SELECT p.scheme,p.value,CASE WHEN %(public)s THEN '' ELSE p.network END AS network,
                e.freq_hz,e.system,{_PERSON_ACTIVITY},{_CLEAR_CALLS}
            FROM {source} GROUP BY 1,2,3,4,5)
            SELECT scheme,value,network,sum(events)::bigint AS events,min(first) AS first,max(last) AS last,
                sum(frames)::bigint AS frames,sum(calls)::bigint AS calls,
                sum(encrypted)::bigint AS encrypted,sum(clear_calls)::bigint AS clear_calls,
                (array_agg(freq_hz {primary}))[1] AS freq_hz,(array_agg(system {primary}))[1] AS system,
                count(*) OVER () AS total FROM tuned GROUP BY 1,2,3
            ORDER BY {order},scheme,value,network LIMIT %(most)s"""
    detail = f",{_CLEAR_CALLS}" if detailed else ""
    return f"""{scoped} SELECT p.scheme,p.value,
        CASE WHEN %(public)s THEN '' ELSE p.network END AS network,{_PERSON_ACTIVITY}{detail},
        count(*) OVER () AS total FROM {source}
        GROUP BY 1,2,3 ORDER BY {order},scheme,value,network LIMIT %(most)s"""


async def _rank(
    conn: AsyncConnection,
    scope: LiteralString | None,
    values: dict[str, Any],
    view: str,
    order: LiteralString,
    sort: str,
) -> dict[str, Any]:
    scoped = scope or _totals(view, values)
    if view == "channels":
        rows = await _rows(
            conn,
            f"""{scoped}
            SELECT freq_hz,system,{_ACTIVITY},{_CLEAR_CALLS},count(*) OVER () AS total
            FROM scoped e GROUP BY 1,2 ORDER BY {order},freq_hz,system LIMIT %(most)s""",
            values,
        )
    elif view in ("groups", "handsets"):
        query = _person_rank(
            scoped, values, view, order, expanded=scope is not None, detailed=bool(sort)
        )
        rows = await _rows(conn, query, values)
        for row in rows:
            row["who"] = _person(row)
            del row["scheme"], row["value"], row["network"]
        await _channel_names(conn, rows)
        await _name(conn, [row["who"] for row in rows])
    elif view == "affiliations":
        # Last observed directed group use, not proof of current membership. Break
        # simultaneous ties by public identity, not by database import order.
        rows = await _rows(
            conn,
            f"""{scoped}, latest AS (
                SELECT DISTINCT ON (sender) sender,p.scheme,p.value,p.network,e.last_t AS last
                FROM scoped e JOIN {_lookup(values)} p ON p.id=e.recipient
                WHERE sender<>recipient AND {hours.GROUP}
                ORDER BY sender,e.last_t DESC,p.scheme,p.value,p.network)
            SELECT a.scheme AS unit_scheme,a.value AS unit_value,
                CASE WHEN %(public)s THEN '' ELSE a.network END AS unit_network,
                l.scheme,l.value,CASE WHEN %(public)s THEN '' ELSE l.network END AS network,l.last,
                count(*) OVER () AS total FROM latest l JOIN {_lookup(values)} a ON a.id=l.sender
            ORDER BY {order},unit_scheme,unit_value,unit_network LIMIT %(most)s""",
            values,
        )
        for row in rows:
            row["unit"] = _person(
                {
                    "scheme": row.pop("unit_scheme"),
                    "value": row.pop("unit_value"),
                    "network": row.pop("unit_network"),
                }
            )
            row["talkgroup"] = _person(row)
            del row["scheme"], row["value"], row["network"]
        await _name(conn, [row[side] for row in rows for side in ("unit", "talkgroup")])
    else:  # pairs
        # The pair key is public unless a network filter asks for scoped parties.
        rows = await _rows(
            conn,
            f"""{scoped}, counted AS (
            SELECT sender,recipient,e.kind,{_COUNT} FROM scoped e
            WHERE sender<>recipient GROUP BY 1,2,3)
            SELECT a.scheme,a.value,
                CASE WHEN %(public)s THEN '' ELSE a.network END AS network,
                b.scheme AS to_scheme,b.value AS to_value,
                CASE WHEN %(public)s THEN '' ELSE b.network END AS to_network,
                sum(events)::bigint AS events,kind::text,
                min(first) AS first,max(last) AS last,count(*) OVER () AS total
            FROM counted JOIN {_lookup(values)} a ON a.id=sender JOIN {_lookup(values)} b ON b.id=recipient
            GROUP BY 1,2,3,4,5,6,counted.kind
            HAVING a.scheme<>b.scheme OR a.value<>b.value
                OR (CASE WHEN %(public)s THEN '' ELSE a.network END)<>(CASE WHEN %(public)s THEN '' ELSE b.network END)
            ORDER BY {order},a.scheme,a.value,network,b.scheme,b.value,to_network,counted.kind
            LIMIT %(most)s""",
            values,
        )
        for row in rows:
            row["from"] = _person(row)
            row["to"] = _person(
                {
                    "scheme": row.pop("to_scheme"),
                    "value": row.pop("to_value"),
                    "network": row.pop("to_network"),
                }
            )
            del row["scheme"], row["value"], row["network"]
        await _name(conn, [row[side] for row in rows for side in ("from", "to")])
    if view == "channels":
        await _channel_names(conn, rows)
    total = rows[0]["total"] if rows else 0
    for row in rows:
        del row["total"]
    return {"rows": rows, "total": total}


async def _counts(
    conn: AsyncConnection,
    request: Request,
    values: dict[str, Any],
    view: str,
    where: LiteralString,
    monthly: bool,
    *,
    channel_detail: bool,
) -> tuple[LiteralString | None, dict[str, Any]]:
    """Exclude previous loads. A null scope lets each view read its own recording totals."""
    asked = request.query_params
    extra = _META.keys() - {"slot", "kind", "frame", "activity"}
    # Stored direction endpoints are public ids, so a scoped party filter must walk events.
    scoped_party = any(values.get(f"{name}_network") for name in _ID_FILTERS)
    if (
        not scoped_party
        and not any(asked.get(name) for name in ("after", "before", "through"))
        and not extra.intersection(values)
        and await refresh.existing(conn, "viewer_derived.trunked_hour")
    ):
        whole = (
            not channel_detail
            and not asked.get("system")
            and values.keys() <= {"protocols", "most", "systems", "public"}
            and await refresh.existing(conn, "viewer_derived.trunked_total")
            and not await _stale_channel_totals(conn)
        )
        # Copies agree on protocol, frame type and slot. Time, frequency or a
        # party filter can exclude the winner. Let the filtered walk choose again.
        sensitive = any(
            asked.get(key) for key in ("from", "to", "freq", "activity", "talkgroup", *_ID_FILTERS)
        )
        copies = (
            """EXISTS(SELECT FROM viewer_derived.trunked_hour h
            JOIN protocol p ON p.id=h.protocol_id WHERE h.has_copies AND p.name=ANY(%(protocols)s))"""
            if sensitive
            else "false"
        )
        [state] = await _rows(
            conn,
            f"""SELECT {copies} AS copies,
                count(*) FILTER (WHERE l.stamp=s.stamp) AS ready,
                array_agg(recording) FILTER (WHERE l.stamp IS DISTINCT FROM s.stamp) AS skipped
                FROM ({await refresh._stamps(conn)}) s FULL JOIN
                    (SELECT recording,stamp FROM viewer_derived.loaded WHERE step=%(step)s) l
                    USING(recording)""",
            {"step": hours.TOTALS if whole else hours.STEP, "protocols": values["protocols"]},
        )
        top = await paging.last_id(conn)
        marker = asked.get("marker")
        current = not marker or paging._open(marker).marker == top
        if state["ready"] and current and not state["copies"]:
            values["skipped"] = state["skipped"] or []
            page = {
                "marker": paging._seal(paging._Place(top)),
                "after": None,
                "searched_back_to": None,
                "pending": len(values["skipped"]),
            }
            if whole:
                return None, page
            saved, _ = _scope(request, frames=view == "frames", hourly=True)
            if (
                monthly
                and (slot := values.get("slot"))
                and slot.isascii()
                and slot.isdigit()
                and len(slot) <= 5
            ):
                values["slot"] = str(int(slot))
            values.update(lo=values.get("from"), hi=values.get("to"))
            scoped = f"""WITH span AS (SELECT coalesce(%(lo)s::timestamptz,'-infinity') lo,
                coalesce(%(hi)s::timestamptz,'infinity') hi), scoped AS (
                SELECT e.freq_hz,e.kind,e.encrypted,e.frame_type,e.activity,e.who,e.sender,e.recipient,
                    %(systems)s::jsonb->>p.name AS system,b.n,b.first_t,b.last_t
                FROM viewer_derived.trunked_hour e JOIN protocol p ON p.id=e.protocol_id
                CROSS JOIN span CROSS JOIN LATERAL (
                    SELECT e.n,e.first_t,e.last_t WHERE e.first_t>=lo AND e.last_t<hi
                    UNION ALL SELECT count(*),min(t),max(t) FROM unnest(e.times) t
                    WHERE (e.first_t<lo OR e.last_t>=hi) AND t>=lo AND t<hi HAVING count(*)>0
                ) b WHERE e.hour<hi AND e.hour>lo-interval '1 hour'
                AND {_current(values)} AND {saved})"""
            return scoped, page

    page = await _window(conn, request, where, values, paging.COUNTED, view, monthly=monthly)
    # Keep the more expensive classifications out of views that do not need them.
    detail = join = ""
    if view == "timeline":
        detail = f",{hours.activity(monthly)} AS activity"
    elif view in ("overview", "groups", "handsets", "pairs", "affiliations"):
        detail = ",people.*"
        join = f"CROSS JOIN LATERAL ({hours.people(monthly, scoped=not values.get('public', True))}) people"
    return (
        f"""WITH scoped AS (SELECT e.t AS first_t,e.t AS last_t,1 AS n,e.freq_hz,
        e.kind,e.encrypted,e.frame_type,%(systems)s::jsonb->>p.name AS system{detail}
        FROM {_SELECTED} JOIN protocol p ON p.id=e.protocol_id {join})""",
        page,
    )


async def summary(request: Request) -> JSONResponse:
    """Count the chosen activity or rank its channels, identities and directed pairs."""
    asked = request.query_params
    view = asked.get("view", "overview")
    if view not in _VIEWS:
        raise Problem("bad_filter", "Choose a trunked radio view.")
    sort = asked.get("sort", "")
    order = _order(view, sort) if sort or view in _RANK_SORT else ""
    # Recording totals do not carry tuning per person, or protection per channel.
    channel_detail = bool(sort) and view == "groups"
    async with _read(request) as conn:
        monthly = await paging.monthly(conn)
        where, values = _scope(request, frames=view == "frames", monthly=monthly)
        values["most"] = 7 if view == "overview" else (None if asked.get("all") == "yes" else 40)
        values["systems"] = Jsonb(hours.PROTOCOLS)
        scope, page = await _counts(
            conn, request, values, view, where, monthly, channel_detail=channel_detail
        )
        # Only channels count every event exactly once, including those without identities.
        scoped = scope or _totals(view if view in ("frames", "timeline") else "channels", values)
        found: dict[str, Any]
        if view in ("frames", "timeline"):
            label = _FRAME if view == "frames" else "activity"
            breakdown = await _rows(
                conn,
                f"""{scoped} SELECT {label} AS label,sum(n)::bigint AS events
                FROM scoped e GROUP BY 1 ORDER BY events DESC,1""",
                values,
            )
            found = {"breakdown": breakdown, "events": sum(row["events"] for row in breakdown)}
        elif view == "overview":
            found = await _overview(conn, scope, values, order)
        else:
            found = await _rank(conn, scope, values, view, order, sort)
            if "ids" in values:
                found["events"] = len(values["ids"])
            else:
                [total] = await _rows(
                    conn,
                    f"{scoped} SELECT coalesce(sum(n),0)::bigint AS events FROM scoped",
                    values,
                )
                found.update(total)
    return JSONResponse(
        {
            **found,
            **page,
            "count_state": "at least" if page["after"] or page.get("pending") else "exact",
            "as_of": stamp(datetime.now(UTC)),
            "writable": bool(request.app.state.settings.edit_dsn),
        }
    )


async def arrivals(request: Request) -> JSONResponse:
    """Check for matching items loaded after this list began, even at older times."""
    view = request.query_params.get("view", "frames")
    if view not in ("frames", "timeline"):
        raise Problem("bad_filter", "Choose frames or a timeline.")
    async with _read(request) as conn:
        where, values = _scope(request, frames=view == "frames", monthly=await paging.monthly(conn))
        found = await paging.arrivals(
            conn,
            request.query_params.get("marker", ""),
            where=_matching(where, values),
            params=values,
        )
    return JSONResponse(found)


async def sites(request: Request) -> JSONResponse:
    """Summarise checked DMR and TETRA topology broadcasts in a bounded section."""
    async with _read(request) as conn:
        monthly = await paging.monthly(conn)
        where, values = _scope(request, frames=True, monthly=monthly)
        values["protocols"] = [
            name for name in values["protocols"] if name in trunked_sites.PROTOCOLS
        ]
        page = await _window(
            conn,
            request,
            f"{where} AND ({trunked_sites.WHERE})",
            values,
            200,
            "sites",
            monthly=monthly,
        )
        rows = await _rows(
            conn,
            f"""SELECT {trunked_sites.columns(monthly)} FROM {_SELECTED}
            JOIN recording r ON r.id=e.recording_id ORDER BY e.t DESC,e.uid DESC,r.uid DESC""",
            values,
        )
    return JSONResponse({**page, "sites": trunked_sites.summarise(rows)})


routes = [
    Route("/trunked/sites", sites),
    Route("/trunked/items", items),
    Route("/trunked/summary", summary),
    Route("/trunked/arrivals", arrivals),
]
