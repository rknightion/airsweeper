"""Counts and overviews from the summary tables. None of these reads the items themselves."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, LiteralString
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from airsweeper.viewer import refresh
from airsweeper.viewer.api.changes import tables
from airsweeper.viewer.edits.store import copy_there
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.ids import Identity
from airsweeper.viewer.names import title
from airsweeper.viewer.paging import stamp
from airsweeper.viewer.query.match import channel_identities, named_or_suggested
from airsweeper.viewer.query.walk import Clock
from airsweeper.viewer.refresh import identities as activity
from airsweeper.viewer.refresh import summaries

_MOST = 1000
Span = tuple[datetime, datetime]


@asynccontextmanager
async def _open(request: Request) -> AsyncGenerator[AsyncConnection]:
    async with tables(request.app.state.db.read()) as conn:
        if not await copy_there(conn):
            raise Problem("no_copy", "The search copy is not there now.", 503, retry=True)
        yield conn


def _time(request: Request, name: str) -> datetime:
    try:
        # A plus sign in an address means a space.
        value = datetime.fromisoformat(request.query_params.get(name, "").replace(" ", "+"))
        value = value.astimezone(UTC) if value.tzinfo else None
    except ValueError, OverflowError:
        value = None
    if not value or value != value.replace(minute=0, second=0, microsecond=0):
        message = f"{name} must be a whole hour with its time zone, such as 2025-01-01T20:00Z."
        raise Problem("bad_time", message)
    return value


def _span(request: Request) -> Span:
    start, end = _time(request, "from"), _time(request, "to")
    if start >= end:
        raise Problem("bad_time", "from must be before to.")
    return start, end


def _limit(request: Request) -> int:
    text = request.query_params.get("limit", "100")
    if not (text.isascii() and text.isdigit() and len(text) < 10 and int(text)):
        raise Problem("bad_number", "limit must be a whole number above 0.")
    return min(int(text), _MOST)


def _hertz(request: Request, name: str) -> int | None:
    text = request.query_params.get(name)
    if text is None:
        return None
    if not (text.isascii() and text.isdigit() and len(text) < 16):
        raise Problem("bad_number", f"{name} must be a whole number of hertz.")
    return int(text)


def _zone(request: Request) -> str | None:
    """The time zone whose days are wanted, or None for one row over the whole time."""
    name = request.query_params.get("days")
    if name is None:
        return None
    try:
        return ZoneInfo(name).key
    except (ValueError, OSError, KeyError) as error:
        raise Problem("bad_zone", "days must be a time zone, such as Europe/London.") from error


def _who(request: Request) -> Identity | None:
    text = request.query_params.get("identity")
    if text is None:
        return None
    who = Identity.parse(text)
    if len(text) > 500 or any("\x00" in part for part in (who.scheme, who.value, who.network)):
        raise Problem("bad_identity", "Give an identity of up to 500 characters.")
    return who


def _choice(request: Request, name: str, choices: tuple[str, ...]) -> str:
    answer = request.query_params.get(name, choices[0])
    if answer not in choices:
        raise Problem("bad_filter", f"{name} must be one of: {', '.join(choices)}.")
    return answer


def _offset(request: Request) -> int:
    offset = _hertz(request, "offset") or 0
    if offset > 2_147_483_647:
        raise Problem("bad_number", "offset is too large.")
    return offset


def _text(request: Request, name: str) -> str:
    value = request.query_params.get(name, "").strip()
    if len(value) > 120 or "\x00" in value:
        raise Problem("bad_filter", f"{name} must be text of up to 120 characters.")
    return value


_ORDER: dict[str, LiteralString] = {
    "events": "events DESC",
    "first": "first ASC",
    "last": "last DESC",
    "calls": "calls DESC",
    "frequency": "freq_hz ASC",
    "airtime": "seconds DESC NULLS LAST",
}


async def _rows(conn: AsyncConnection, query: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(query.encode(), values)
        rows = await cursor.fetchall()
    for row in rows:
        row |= {name: stamp(value) for name, value in row.items() if isinstance(value, datetime)}
    return rows


async def counts(conn: AsyncConnection, span: Span) -> dict[str, Any]:
    """How many items there are of each kind, type, receiver and check state, and in each hour.

    Faint bursts are apart, because they may be nothing at all. "windows" are places where a
    search noted only some energy.
    """
    values = {"start": span[0], "end": span[1]}
    rows = await _rows(
        conn,
        f"""WITH part AS MATERIALIZED (SELECT a.hour,a.kind::text AS kind,a.checked::text AS checked,
                a.encrypted,a.protocol_id,a.recording_id,sum(a.events)::bigint AS events
            FROM {await summaries.activity(conn)} a WHERE a.hour>=%(start)s AND a.hour<%(end)s
            GROUP BY 1,2,3,4,5,6)
        SELECT grouping(a.kind,p.name,r.radio,a.checked,a.encrypted,a.hour) AS level,a.kind,
            coalesce(p.name,'') AS type,r.radio AS receiver,a.checked,a.encrypted,a.hour,
            sum(a.events)::bigint AS events
        FROM part a JOIN radio.recording r ON r.id=a.recording_id
        LEFT JOIN radio.protocol p ON p.id=a.protocol_id
        GROUP BY GROUPING SETS ((a.kind),(p.name),(r.radio),(a.checked),(a.encrypted),(a.hour,a.kind),())
        ORDER BY a.hour,events DESC,a.kind,p.name,r.radio,a.checked""",
        values,
    )

    def each(level: int, name: str) -> list[dict[str, Any]]:
        return [{name: r[name], "events": r["events"]} for r in rows if r["level"] == level]

    hours: dict[str, dict[str, int]] = {}
    for row in rows:
        if row["level"] == 0b011110:
            hours.setdefault(row["hour"], {})[row["kind"]] = row["events"]
    faint: list[dict[str, Any]] = []
    if await refresh.existing(conn, "radio.burst_activity"):
        faint = await _rows(
            conn,
            """SELECT a.hour,r.radio AS receiver,sum(a.bursts)::bigint AS bursts,
                sum(a.empty)::bigint AS windows
            FROM radio.burst_activity a JOIN radio.recording r ON r.id=a.recording_id
            WHERE a.hour>=%(start)s AND a.hour<%(end)s GROUP BY 1,2 ORDER BY 1,2""",
            values,
        )
    return {
        "events": sum(row["events"] or 0 for row in rows if row["level"] == 0b111111),
        "encrypted": sum(r["events"] for r in each(0b111101, "encrypted") if r["encrypted"]),
        "kinds": each(0b011111, "kind"),
        "types": [{**one, "title": title(one["type"])} for one in each(0b101111, "type")],
        "receivers": each(0b110111, "receiver"),
        "checks": each(0b111011, "checked"),
        "hours": [{"hour": hour, "kinds": kinds} for hour, kinds in hours.items()],
        "faint": {
            "bursts": sum(row["bursts"] for row in faint),
            "windows": sum(row["windows"] for row in faint),
            "hours": faint,
        },
    }


async def channels(conn: AsyncConnection, values: dict[str, Any]) -> list[dict[str, Any]]:
    """Every frequency with its types. A band has its lower edge and not its upper one."""
    order = _ORDER[values["sort"]]
    # Loaded channel times come from exact-frequency recording totals, not from the MHz buckets.
    with_airtime = values["directory"] or values["sort"] == "airtime"
    clock = await refresh.existing(conn, "radio.recording_activity") if with_airtime else set()
    seconds = "NULL::double precision"
    airtime = ""
    if clock:
        seconds = "s.seconds"
        airtime = """LEFT JOIN (SELECT sum(seconds::double precision) AS seconds, freq_hz FROM (
            SELECT CASE WHEN %(raster)s=0 THEN freq_hz
                ELSE ((freq_hz+%(raster)s/2)/nullif(%(raster)s,0))*%(raster)s END AS freq_hz, seconds
            FROM radio.recording_activity WHERE freq_hz>=coalesce(%(low)s::bigint,0)
                AND (%(high)s::bigint IS NULL OR freq_hz<%(high)s)) x GROUP BY 2) s USING(freq_hz)"""
    return await _rows(
        conn,
        f"""WITH observed AS (SELECT CASE WHEN %(raster)s=0 THEN freq_hz
                ELSE ((freq_hz+%(raster)s/2)/nullif(%(raster)s,0))*%(raster)s END AS bucket_hz,
            freq_hz,protocol,kind,events,first_t,last_t
            FROM viewer_derived.channel WHERE freq_hz>=coalesce(%(low)s::bigint,0)
                AND (%(high)s::bigint IS NULL OR freq_hz<%(high)s)),
        types AS (SELECT bucket_hz AS freq_hz,protocol,kind,sum(events)::bigint AS events,
            min(first_t) AS first,max(last_t) AS last,min(freq_hz) AS low_hz,max(freq_hz) AS high_hz
            FROM observed GROUP BY 1,2,3),
        grouped AS (SELECT freq_hz,sum(events)::bigint AS events,min(first) AS first,max(last) AS last,
            min(low_hz) AS low_hz,max(high_hz) AS high_hz,
            jsonb_agg(jsonb_build_object('type',protocol,'kind',kind,'events',events)
                ORDER BY events DESC,protocol,kind) AS types FROM types GROUP BY 1),
        tuned AS (SELECT bucket_hz AS freq_hz,freq_hz AS exact_hz,protocol AS type,
            sum(events)::bigint AS events FROM observed GROUP BY 1,2,3),
        tunings AS (SELECT freq_hz,jsonb_agg(jsonb_build_object('freq_hz',exact_hz,'type',type,'events',events)
                ORDER BY events DESC,exact_hz,type) AS tunings FROM tuned GROUP BY 1)
        SELECT g.*,coalesce(t.tunings,'[]'::jsonb) AS tunings,{seconds} AS seconds
        FROM grouped g LEFT JOIN tunings t USING(freq_hz) {airtime}
        ORDER BY {order},g.freq_hz LIMIT %(limit)s OFFSET %(offset)s""",
        values,
    )


async def _channel_details(
    conn: AsyncConnection, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Link to a recorded example and return each whole-MHz airtime bucket only once."""
    for row in rows:
        row["recording"] = row["key"] = None
    if not rows:
        return []
    examples = await conn.execute(
        """SELECT q.n,replace(r.uid::text,'-',''),e.event_key FROM unnest(
        %s::bigint[]) WITH ORDINALITY q(hz,n) CROSS JOIN LATERAL (SELECT recording_id,event_key
            FROM radio.event e WHERE e.freq_hz=q.hz ORDER BY e.t DESC,e.id DESC LIMIT 1) e
        JOIN radio.recording r ON r.id=e.recording_id""",
        ([row["low_hz"] for row in rows],),
    )
    async for n, recording, key in examples:
        rows[n - 1].update(recording=recording, key=key)
    return await _rows(
        conn,
        """SELECT a.freq_mhz,coalesce(p.name,'') AS type,
        sum(a.seconds::double precision) AS seconds FROM radio.activity_hour a
        LEFT JOIN radio.protocol p ON p.id=a.protocol_id WHERE a.freq_mhz=ANY(%(mhz)s)
        GROUP BY 1,2 ORDER BY 1,3 DESC,2""",
        {
            "mhz": sorted(
                {
                    hz
                    for row in rows
                    for hz in range(row["low_hz"] // 1_000_000, row["high_hz"] // 1_000_000 + 1)
                }
            ),
        },
    )


_IDENTITY: LiteralString = """ARRAY(SELECT id FROM viewer_derived.identity
    WHERE scheme=%(scheme)s AND value=%(value)s
    AND (%(network)s='' OR network=%(network)s))"""
_DAY: LiteralString = """(CASE WHEN %(zone)s::text IS NOT NULL
    THEN (hour AT TIME ZONE %(zone)s)::date::text END)"""


def _values(span: Span, zone: str | None, who: Identity | None, limit: int) -> dict[str, Any]:
    return {
        "start": span[0],
        "end": span[1],
        "zone": zone,
        "limit": limit,
        "scheme": who.scheme if who else None,
        "value": who.value if who else None,
        "network": who.network if who else None,
    }


def _public(row: dict[str, Any], prefix: str = "", *, scoped: bool = False) -> dict[str, Any]:
    scheme, value = row.pop(prefix + "scheme"), row.pop(prefix + "value")
    network = row.pop(prefix + "network", "") if scoped else ""
    return {
        "id": str(Identity(scheme, value, network)),
        "scheme": scheme,
        "value": value,
        "name": None,
    } | ({"network": network} if network else {})


async def _name(conn: AsyncConnection, shown: list[dict[str, Any]]) -> None:
    """Add the owner's names, scoped-first display with the exact stored value beside it."""
    keys: set[str] = set()
    parts: list[tuple[dict[str, Any], str, str, str]] = []
    for one in shown:
        if "scheme" in one and "value" in one:
            scheme, value, network = one["scheme"], one["value"], one.get("network", "")
        else:
            who = Identity.parse(one["id"])
            scheme, value, network = who.scheme, who.value, who.network
        parts.append((one, scheme, value, network))
        keys.add(one["id"])
        if network:
            keys.add(str(Identity(scheme, value)))
    if not keys:
        return
    rows = await conn.execute(
        "SELECT identity,name FROM viewer.name WHERE identity=ANY(%s) ORDER BY at",
        (sorted(keys),),
    )
    names = dict(await rows.fetchall())
    for one, scheme, value, network in parts:
        stored = names.get(one["id"])
        one["stored"] = stored
        name = stored
        if name is None and network:
            name = names.get(str(Identity(scheme, value)))
        one["name"] = name


# Network-specific queries start at one indexed radio.party instead of changing the meaning
# of an existing unscoped identity or extrapolating a network from the hourly projection.
_SCOPED: LiteralString = """SELECT a.event_id,p.id, a.t
    FROM radio.party p JOIN radio.event_party a ON a.party_id=p.id
    WHERE p.scheme=%(scheme)s AND p.value=%(value)s AND p.network=%(network)s
        AND a.t>=%(start)s AND a.t<%(end)s GROUP BY 1,2,3"""


async def _names(conn: AsyncConnection, scoped: bool) -> Jsonb:
    rows = await conn.execute("SELECT identity,name FROM viewer.name ORDER BY at")
    names: dict[Identity, str] = {}
    async for key, name in rows:
        try:
            one = Identity.parse(key)
        except Problem:
            continue
        if (scoped or not one.network) and str(one) == key:
            names[one] = name
    return Jsonb(
        [
            {"scheme": one.scheme, "value": one.value, "network": one.network, "name": name}
            for one, name in names.items()
        ]
    )


async def identities(conn: AsyncConnection, values: dict[str, Any]) -> list[dict[str, Any]]:
    """The busiest identities in this time, or in each day of it, with items by role and kind."""
    scope = bool(values["network"])
    table = "radio.party" if scope else "viewer_derived.identity"
    network = "i.network"
    order = _ORDER[values["sort"]]
    only = f"AND identity=ANY({_IDENTITY})" if values["scheme"] is not None else ""
    source = f"""SELECT hour,identity,roles,kind,events,first_t,last_t FROM viewer_derived.identity_hour
        WHERE hour>=%(start)s AND hour<%(end)s {only}"""
    if scope:
        source = f"""SELECT date_trunc('hour',s.t,'UTC') AS hour,s.id AS identity,
            array_agg(DISTINCT a.role ORDER BY a.role) AS roles,e.kind::text AS kind,
            1 AS events,s.t AS first_t,s.t AS last_t FROM ({_SCOPED}) s
            JOIN radio.event e ON e.id=s.event_id JOIN radio.event_party a ON a.event_id=s.event_id AND a.party_id=s.id
            GROUP BY s.event_id,s.id,s.t,e.kind"""
    names = await _names(conn, scope) if values["named"] or values["q"] else Jsonb([])
    rows = await _rows(
        conn,
        f"""WITH source AS ({source}), counts AS MATERIALIZED (
        SELECT {_DAY} AS day,s.identity,s.roles,s.kind,sum(s.events) AS events,
            min(s.first_t) AS first,max(s.last_t) AS last
        FROM source s JOIN {table} i ON i.id=s.identity
        LEFT JOIN LATERAL (
            SELECT n.name FROM jsonb_to_recordset(%(names)s::jsonb)
                n(scheme text,value text,network text,name text)
            WHERE n.scheme=i.scheme AND n.value=i.value
                AND (n.network={network} OR (n.network='' AND {network}<>''))
            ORDER BY (n.network={network}) DESC, n.network DESC LIMIT 1
        ) n ON true
        WHERE (%(kind_scheme)s='' OR i.scheme=%(kind_scheme)s)
          AND (%(role)s='' OR s.roles @> ARRAY[%(role)s::text])
          AND (%(named)s='' OR (n.name IS NOT NULL)=(%(named)s='yes'))
          AND (%(q)s='' OR strpos(lower(i.value),lower(%(q)s))>0 OR strpos(lower(n.name),lower(%(q)s))>0)
        GROUP BY 1,2,3,4),
    ranked AS (SELECT day,identity,sum(events)::bigint AS events,min(first) AS first,max(last) AS last
        FROM counts GROUP BY 1,2 ORDER BY day DESC,{order},identity LIMIT %(limit)s OFFSET %(offset)s),
    uses AS (SELECT c.day,c.identity,role,c.kind,sum(c.events)::bigint AS events FROM counts c
        JOIN ranked r ON r.identity=c.identity AND r.day IS NOT DISTINCT FROM c.day
        CROSS JOIN LATERAL unnest(c.roles) x(role) GROUP BY 1,2,3,4)
    SELECT r.day,i.scheme,i.value,{network} AS network,r.first,r.last,r.events,
        jsonb_agg(jsonb_build_object('role',role,'kind',kind,'events',u.events)
            ORDER BY u.events DESC,role,kind) AS uses
    FROM ranked r JOIN uses u ON u.identity=r.identity AND u.day IS NOT DISTINCT FROM r.day
    JOIN {table} i ON i.id=r.identity GROUP BY r.day,i.id,r.first,r.last,r.events
    ORDER BY r.day DESC,r.{order},i.id""",
        values | {"names": names},
    )
    found = [{"identity": _public(row, scoped=True), **row} for row in rows]
    await _name(conn, [row["identity"] for row in found])
    return found


async def pairs(conn: AsyncConnection, values: dict[str, Any]) -> list[dict[str, Any]]:
    """Who talks to whom. An item that names several of either is left out."""
    order = _ORDER[values["sort"]]
    if values["network"]:
        rows = await _rows(
            conn,
            f"""SELECT f.day,a.scheme AS a_scheme,a.value AS a_value,b.scheme AS b_scheme,
            b.value AS b_value,a.network AS a_network,b.network AS b_network,f.events,f.calls,
            f.first,f.last
            FROM (SELECT {_DAY} AS day,sender,receiver,sum(events)::bigint AS events,
                    coalesce(sum(events) FILTER (WHERE kind='call'),0)::bigint AS calls,
                    min(first_t) AS first,max(last_t) AS last FROM (
                WITH matching AS MATERIALIZED ({_SCOPED}),
                people AS (SELECT m.event_id AS id,p.id AS identity,p.scheme,
                    array_agg(DISTINCT x.role ORDER BY x.role) AS roles FROM matching m
                    JOIN radio.event_party x ON x.event_id=m.event_id JOIN radio.party p ON p.id=x.party_id
                    WHERE (p.scheme='ip')=(%(scheme)s='ip') GROUP BY 1,2,3),
                {activity.directed_pairs()}
                SELECT date_trunc('hour',e.t,'UTC') AS hour,sender,receiver,1 AS events,e.kind,
                    e.t AS first_t,e.t AS last_t FROM directed g JOIN radio.event e ON e.id=g.id
                    JOIN matching m ON m.event_id=g.id AND m.id IN (sender,receiver)) x
                GROUP BY 1,2,3 ORDER BY day DESC,{order},sender,receiver LIMIT %(limit)s OFFSET %(offset)s) f
            JOIN radio.party a ON a.id=f.sender JOIN radio.party b ON b.id=f.receiver
            WHERE a.scheme<>b.scheme OR a.value<>b.value OR a.network<>b.network
            ORDER BY f.day DESC,f.{order},a.id,b.id""",
            values,
        )
        found = [
            {"from": _public(row, "a_", scoped=True), "to": _public(row, "b_", scoped=True), **row}
            for row in rows
        ]
    else:
        only = (
            f"AND (sender=ANY({_IDENTITY}) OR receiver=ANY({_IDENTITY}))"
            if values["scheme"] is not None
            else ""
        )
        rows = await _rows(
            conn,
            f"""SELECT f.day,f.a_scheme,f.a_value,f.b_scheme,f.b_value,f.events,f.calls,f.first,f.last
            FROM (SELECT {_DAY} AS day,a.scheme AS a_scheme,a.value AS a_value,
                    b.scheme AS b_scheme,b.value AS b_value,
                    sum(p.events)::bigint AS events,
                    coalesce(sum(p.events) FILTER (WHERE p.kind='call'),0)::bigint AS calls,
                    min(p.first_t) AS first,max(p.last_t) AS last
                FROM viewer_derived.pair_hour p
                JOIN viewer_derived.identity a ON a.id=p.sender
                JOIN viewer_derived.identity b ON b.id=p.receiver
                WHERE p.hour>=%(start)s AND p.hour<%(end)s {only}
                GROUP BY 1,2,3,4,5
                HAVING a.scheme<>b.scheme OR a.value<>b.value
                ORDER BY day DESC,{order},a_scheme,a_value,b_scheme,b_value
                LIMIT %(limit)s OFFSET %(offset)s) f
            ORDER BY f.day DESC,f.{order},f.a_scheme,f.a_value,f.b_scheme,f.b_value""",
            values,
        )
        found = [{"from": _public(row, "a_"), "to": _public(row, "b_"), **row} for row in rows]
    await _name(conn, [row[side] for row in found for side in ("from", "to")])
    return found


def _reply(state: dict[str, Any], name: str, rows: list[Any], limit: int) -> JSONResponse:
    return JSONResponse({**state, name: rows[:limit], "more": len(rows) > limit})


async def show_counts(request: Request) -> JSONResponse:
    """Count items by kind, type, receiver, check state and hour, and faint bursts apart.

    "from" and "to" are whole hours, and "to" is left out.
    """
    span = _span(request)
    async with _open(request) as conn:
        return JSONResponse({**await refresh.status(conn), **await counts(conn, span)})


async def show_channels(request: Request) -> JSONResponse:
    """List the frequencies in use with their types. Give "low" and "high" in hertz for a band."""
    low, high, limit = _hertz(request, "low"), _hertz(request, "high"), _limit(request)
    directory = _choice(request, "directory", ("no", "yes")) == "yes"
    values = {
        "low": low,
        "high": high,
        "limit": limit + 1,
        "directory": directory,
        "raster": int(_choice(request, "raster", ("0", "6250", "12500"))),
        "sort": _choice(request, "order", ("frequency", "events", "airtime", "first", "last")),
        "offset": _offset(request),
    }
    async with _open(request) as conn:
        rows = await channels(conn, values)
        state = await refresh.status(conn, summaries.CHANNELS)
        if rows:
            channels_ = [
                channel_identities([one["type"] for one in row["types"]], row["freq_hz"])
                for row in rows
            ]
            named = await named_or_suggested(conn, channels_, [None] * len(rows))
            for row, (channel_name, suggestion) in zip(rows, named, strict=True):
                if channel_name:
                    row["channel_name"] = channel_name
                if suggestion:
                    row["suggestion"] = suggestion
        if directory:
            state["activity_mhz"] = await _channel_details(conn, rows[:limit])
        else:
            for row in rows:
                for key in ("seconds", "low_hz", "high_hz"):
                    row.pop(key)
        return _reply(state, "channels", rows, limit)


async def show_identities(request: Request) -> JSONResponse:
    """List the busiest identities, or one of them. "days" names a time zone to split by day."""
    limit = _limit(request)
    values = _values(_span(request), _zone(request), _who(request), limit + 1) | {
        "kind_scheme": _text(request, "scheme"),
        "role": _text(request, "role"),
        "named": _choice(request, "named", ("", "yes", "no")),
        "q": _text(request, "q"),
        "sort": _choice(request, "order", ("events", "first", "last")),
        "offset": _offset(request),
    }
    async with _open(request) as conn, Clock(8.0).limit(conn):
        rows = await identities(conn, values)
        state = await refresh.status(conn, activity.STEP)
        state["writable"] = bool(request.app.state.settings.edit_dsn)
        return _reply(state, "identities", rows, limit)


async def show_pairs(request: Request) -> JSONResponse:
    """List who talks to whom. Takes the same choices as the list of identities."""
    limit = _limit(request)
    values = _values(_span(request), _zone(request), _who(request), limit + 1) | {
        "sort": _choice(request, "order", ("events", "calls", "first", "last")),
        "offset": _offset(request),
    }
    async with _open(request) as conn, Clock(8.0).limit(conn):
        rows = await pairs(conn, values)
        return _reply(await refresh.status(conn, summaries.PARTIES), "pairs", rows, limit)


routes = [
    Route("/summary/counts", show_counts),
    Route("/summary/channels", show_channels),
    Route("/summary/identities", show_identities),
    Route("/summary/pairs", show_pairs),
]
