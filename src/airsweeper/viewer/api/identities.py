"""Everything that one identity did: how much of what, in which role, and with whom.

An identity is a scheme and a value, so the same number on two systems is two of them. An item counts
once, also when it names the identity in two roles.

Every number here comes from the same places: the hourly tables of refresh/identities.py for the
recordings that they have read, and the items themselves for all else, which is a part of an hour, or
a recording that was loaded a moment ago. So the numbers are those of the search service too.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection, errors
from psycopg.rows import dict_row
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from airsweeper.viewer import civil, ids, paging, refresh
from airsweeper.viewer.api.changes import tables
from airsweeper.viewer.api.search import _there
from airsweeper.viewer.api.summary import _name
from airsweeper.viewer.edits import store
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.ids import Identity
from airsweeper.viewer.paging import stamp
from airsweeper.viewer.query.filter import Filter
from airsweeper.viewer.query.search import _hours
from airsweeper.viewer.query.walk import Clock
from airsweeper.viewer.refresh.identities import STEP, WHAT, direction_roles

_MOST = 500  # identities in one list
_NEW_SECONDS = 2.0  # for recordings that the hourly tables have not read yet
Row = dict[str, Any]


@dataclass(slots=True)
class Tally:
    """A number of items, with the first and the last of them."""

    events: int = 0
    first: datetime | None = None
    last: datetime | None = None

    def add(self, row: Row) -> None:
        self.events += row["events"]
        self.first = min(self.first or row["first_t"], row["first_t"])
        self.last = max(self.last or row["last_t"], row["last_t"])

    def json(self) -> Row:
        edges = {"first": self.first, "last": self.last}
        return {"events": self.events} | {k: stamp(v) if v else None for k, v in edges.items()}


async def _rows(conn: AsyncConnection, query: str, values: Row) -> list[Row]:
    async with conn.cursor(row_factory=dict_row) as cursor:
        # Not prepared: a general plan would not know how busy an identity is.
        await cursor.execute(query.encode(), values, prepare=False)
        return await cursor.fetchall()


@dataclass(slots=True)
class Reader:
    """Reads the items of some identities in a time, up to the marker of a list."""

    conn: AsyncConnection
    given: Filter
    marker: int
    values: Row = field(default_factory=dict)
    whole: str = "TRUE"
    rest: str = "FALSE"
    complete: bool = True

    @classmethod
    async def open(
        cls, conn: AsyncConnection, who: Iterable[Identity], given: Filter, marker: str | None
    ) -> Reader:
        await conn.execute("SET LOCAL jit=off")
        if marker is None:
            number = await paging.last_id(conn)
        else:
            number = paging._open(marker).marker
        whole, rest, times = _hours(given.start, given.end)
        new = Reader(conn, given, number, whole=whole, rest=rest)
        who = list(who)
        if len(who) == 1 and who[0].network:
            scope = who[0]
            parties = await conn.execute(
                "SELECT id FROM radio.party WHERE scheme=%s AND network=%s AND value=%s",
                (scope.scheme, scope.network, scope.value),
            )
            new.values = times | {
                "marker": number,
                "scoped": True,
                "parties": [key async for (key,) in parties],
                "new": [],
            }
            return new
        # A recording with items after the marker is read directly, and so is one that the tables
        # have not read, or read before it was loaded again. One that has gone has no items there.
        skipped = await _rows(
            conn,
            f"""SELECT recording,(SELECT id FROM recording WHERE uid=recording) AS id FROM (
                SELECT recording FROM ({await refresh._stamps(conn)}) s
                    FULL JOIN (SELECT recording,stamp FROM viewer_derived.loaded WHERE step=%(step)s) l
                    USING(recording) WHERE l.stamp IS DISTINCT FROM s.stamp
                UNION SELECT r.uid FROM recording r WHERE r.id IN
                    (SELECT recording_id FROM event WHERE id>%(marker)s)) x""",
            {"step": STEP, "marker": number},
        )
        new.values = times | {
            "schemes": [one.scheme for one in who],
            "names": [one.value for one in who],
            "marker": number,
            "scoped": False,
            "skipped": [row["recording"] for row in skipped],
            "new": [row["id"] for row in skipped if row["id"] is not None],
        }
        asked = (
            "JOIN unnest(%(schemes)s::text[],%(names)s::text[]) a(scheme,value) USING(scheme,value)"
        )
        for name, table in (("parties", "radio.party"), ("numbers", "viewer_derived.identity")):
            where = "WHERE network=''" if name == "numbers" else ""
            found = await _rows(conn, f"SELECT id FROM {table} {asked} {where}", new.values)
            new.values[name] = [row["id"] for row in found]
        # A public identity with parties in several networks must count each item once,
        # so read its items directly rather than adding the scoped hourly rows.
        new.values["combined"] = len(new.values["numbers"]) > 1
        return new

    async def _read(self, stored: str, direct: str) -> list[Row]:
        """The rows of both sources. "direct" is SQL around the items, which has a place for them."""
        people = """SELECT event_id,p.scheme,p.value,array_agg(DISTINCT role ORDER BY role) AS roles
            FROM event_party a JOIN party p ON p.id=a.party_id WHERE party_id=ANY(%(parties)s)"""
        if self.values["scoped"] or self.values.get("combined"):
            exact = f"""({people} AND (%(_start)s::timestamptz IS NULL OR a.t>=%(_start)s)
                AND (%(_end)s::timestamptz IS NULL OR a.t<%(_end)s) AND event_id<=%(marker)s
                GROUP BY 1,2,3) x JOIN event e ON e.id=x.event_id"""
            try:
                async with Clock(_NEW_SECONDS).limit(self.conn):
                    return await _rows(self.conn, direct.format(exact), self.values)
            except errors.QueryCanceled:
                self.complete = False
                if self.values.get("combined"):
                    return await _rows(
                        self.conn,
                        f"{stored} AND {self.whole} AND recording<>ALL(%(skipped)s)",
                        self.values,
                    )
                return []
        found = await _rows(
            self.conn, f"{stored} AND {self.whole} AND recording<>ALL(%(skipped)s)", self.values
        )
        if self.rest != "FALSE":
            edges = f"""({people} AND ({self.rest}) GROUP BY 1,2,3) x
                CROSS JOIN LATERAL (SELECT * FROM event WHERE id=x.event_id OFFSET 0) e
                WHERE e.recording_id<>ALL(%(new)s)"""
            found += await _rows(self.conn, direct.format(edges), self.values)
        if self.values["new"]:
            new = f"""event e CROSS JOIN LATERAL ({people} AND event_id=e.id GROUP BY 1,2,3 OFFSET 0) x
                WHERE e.recording_id=ANY(%(new)s) AND e.id<=%(marker)s
                AND (%(_start)s::timestamptz IS NULL OR e.t>=%(_start)s)
                AND (%(_end)s::timestamptz IS NULL OR e.t<%(_end)s)"""
            try:
                async with Clock(_NEW_SECONDS).limit(self.conn):
                    found += await _rows(self.conn, direct.format(new), self.values)
            except errors.QueryCanceled:
                self.complete = False
        return found

    async def uses(self, *, hourly: bool = False) -> list[Row]:
        """Count items by identity, role and kind, keeping their UTC hours for the activity plot."""
        stored_hour = ",h.hour" if hourly else ""
        direct_hour = ",date_trunc('hour',e.t,'UTC') AS hour" if hourly else ""
        group_hour = ",9" if hourly else ""
        return await self._read(
            f"""SELECT i.scheme,i.value,h.roles,h.kind,h.what,h.events,h.first_t,h.last_t{stored_hour}
            FROM viewer_derived.identity_hour h JOIN viewer_derived.identity i ON i.id=h.identity
            WHERE h.identity=ANY(%(numbers)s)""",
            f"""SELECT x.scheme,x.value,x.roles,e.kind::text AS kind,{WHAT} AS what,
                count(*) AS events,min(e.t) AS first_t,max(e.t) AS last_t{direct_hour}
                FROM {{}} GROUP BY 1,2,3,4,5{group_hour}""",
        )

    async def met(self) -> list[Row]:
        """The other identities that these items name."""
        return await self._read(
            """SELECT i.scheme,i.value,CASE WHEN %(scoped)s THEN i.network ELSE '' END AS network,
                h.kind,h.events,h.first_t,h.last_t,h.roles,h.other_roles
            FROM viewer_derived.met_hour h JOIN viewer_derived.identity i ON i.id=h.other
            WHERE h.identity=ANY(%(numbers)s)""",
            """SELECT o.scheme,o.value,m.kind,m.roles,o.other_roles,count(*) AS events,
                    min(m.t) AS first_t,max(m.t) AS last_t,o.network
                FROM (SELECT e.id,e.kind::text AS kind,e.t,x.scheme,x.value,x.roles FROM {}) m CROSS JOIN LATERAL
                    (SELECT p.scheme,p.value,CASE WHEN %(scoped)s THEN p.network ELSE '' END AS network,
                        array_agg(DISTINCT role ORDER BY role) AS other_roles
                     FROM event_party a JOIN party p ON p.id=a.party_id WHERE event_id=m.id
                       AND CASE WHEN %(scoped)s THEN p.id<>ALL(%(parties)s)
                           ELSE (p.scheme,p.value)<>(m.scheme,m.value) END
                     GROUP BY 1,2,3) o
                GROUP BY 1,2,3,4,5,9""",
        )

    async def edited(self) -> int:
        """Frames with an edit of the owner. Every list shows them among the ordinary items."""
        [row] = await _rows(
            self.conn,
            f"""SELECT count(*) AS n FROM viewer.item v JOIN recording r ON r.uid=v.recording
            JOIN {store.KEYED_EVENT.format(w="v")}
            WHERE v.kind='frame' AND e.kind='frame' AND e.id<=%(marker)s
                AND (%(_start)s::timestamptz IS NULL OR e.t>=%(_start)s)
                AND (%(_end)s::timestamptz IS NULL OR e.t<%(_end)s)
                AND EXISTS(SELECT FROM viewer.edit d WHERE d.item=v.id)
                AND EXISTS(SELECT FROM event_party x WHERE x.event_id=e.id AND x.party_id=ANY(%(parties)s))""",
            self.values,
        )
        return row["n"]

    @property
    def state(self) -> str:
        return "exact" if self.complete else "stale"


def _shown(who: Identity) -> Row:
    """An identity for a reply. _name() adds what the owner calls it."""
    return {
        "id": str(who),
        "scheme": who.scheme,
        "value": who.value,
        "network": who.network or None,
    }


async def _listed(
    conn: AsyncConnection, found: list[Identity], marker: str | None = None
) -> tuple[list[Row], str]:
    """Each identity with the number of its items at any time."""
    ordinary = [one for one in found if not one.network]
    scoped = [one for one in found if one.network]
    reader = await Reader.open(conn, ordinary, Filter(), marker)
    totals = {one: Tally() for one in found}
    for row in await reader.uses() if ordinary else []:
        totals[Identity(row["scheme"], row["value"])].add(row)
    if scoped:
        try:
            async with Clock(_NEW_SECONDS).limit(conn):
                rows = await _rows(
                    conn,
                    """WITH asked AS (
                    SELECT p.id,p.scheme,p.value,p.network FROM party p JOIN unnest(
                        %(schemes)s::text[],%(names)s::text[],%(networks)s::text[])
                            a(scheme,value,network) USING(scheme,value,network))
                    SELECT a.scheme,a.value,a.network,count(DISTINCT x.event_id) AS events,
                        min(x.t) AS first_t,max(x.t) AS last_t FROM asked a JOIN event_party x ON x.party_id=a.id
                    WHERE x.event_id<=%(marker)s GROUP BY 1,2,3""",
                    {
                        "schemes": [one.scheme for one in scoped],
                        "names": [one.value for one in scoped],
                        "networks": [one.network for one in scoped],
                        "marker": reader.marker,
                    },
                )
            for row in rows:
                totals[Identity(row["scheme"], row["value"], row["network"])].add(row)
        except errors.QueryCanceled:
            reader.complete = False
    shown = [_shown(one) for one in found]
    await _name(conn, shown)
    return [
        who | tally.json() for who, tally in zip(shown, totals.values(), strict=True)
    ], reader.state


async def _local_hours(reader: Reader, zone: ZoneInfo) -> list[list[int]]:
    # Only needed when a UTC aggregate straddles a local hour. Do not shift an
    # indivisible count to one side of a part-hour offset or clock change.
    rows = await _rows(
        reader.conn,
        """SELECT extract(isodow FROM wall)::int-1 AS day, extract(hour FROM wall)::int AS hour,
            count(*) AS n FROM (
                SELECT e.t AT TIME ZONE %(zone)s AS wall FROM (
                    SELECT DISTINCT event_id FROM event_party WHERE party_id=ANY(%(parties)s)
                ) p CROSS JOIN LATERAL (SELECT id,t,recording_id FROM event
                    WHERE id=p.event_id OFFSET 0) e
                WHERE e.id<=%(marker)s AND e.recording_id<>ALL(%(omit)s)
                    AND (%(_start)s::timestamptz IS NULL OR e.t>=%(_start)s)
                    AND (%(_end)s::timestamptz IS NULL OR e.t<%(_end)s)
            ) hits GROUP BY 1,2""",
        reader.values | {"zone": zone.key, "omit": [] if reader.complete else reader.values["new"]},
    )
    hourly = [[0] * 24 for _ in range(7)]
    for row in rows:
        hourly[row["day"]][row["hour"]] = row["n"]
    return hourly


async def one(
    conn: AsyncConnection,
    who: Identity,
    given: Filter,
    marker: str | None,
    most: int,
    *,
    zone: ZoneInfo | None = None,
) -> Row:
    """The numbers of one identity. "roles" can add up to more than the items, which count once."""
    reader = await Reader.open(conn, [who], given, marker)
    total = Tally()
    kinds: dict[str, Tally] = {}
    parts: dict[tuple[str, str], Tally] = {}
    roles: dict[tuple[str, ...], dict[str, int]] = {}
    hourly = [[0] * 24 for _ in range(7)]
    split = False
    for row in await reader.uses(hourly=True):
        hour = row["hour"].astimezone(UTC)
        if zone is not None:
            hour = row["first_t"].astimezone(zone)
            last = row["last_t"].astimezone(zone)
            split |= (hour.date(), hour.hour, hour.utcoffset()) != (
                last.date(),
                last.hour,
                last.utcoffset(),
            )
        hourly[hour.weekday()][hour.hour] += row["events"]
        kind, what = row["kind"], row["what"]
        for tally in (
            total,
            kinds.setdefault(kind, Tally()),
            parts.setdefault((kind, what), Tally()),
        ):
            tally.add(row)
        for key in ((), (kind,), (kind, what)):
            by_role = roles.setdefault(key, {})
            for role in row["roles"]:
                by_role[role] = by_role.get(role, 0) + row["events"]
    if split and zone is not None:
        hourly = await _local_hours(reader, zone)
    met: dict[Identity, tuple[Tally, dict[str, int]]] = {}
    directions: dict[Identity, dict[str, int]] = {}
    for row in await reader.met():
        other = Identity(row["scheme"], row["value"], row.get("network", ""))
        tally, by_kind = met.setdefault(other, (Tally(), {}))
        edge = directions.setdefault(other, {"sent": 0, "received": 0, "undirected": 0})
        here, there = set(row["roles"]), set(row["other_roles"])
        sender, receiver = direction_roles(who.scheme)
        other_sender, other_receiver = direction_roles(other.scheme)
        sent = bool(here & sender and there & other_receiver)
        received = bool(there & other_sender and here & receiver)
        key = "undirected" if sent == received else "sent" if sent else "received"
        edge[key] += row["events"]
        tally.add(row)
        by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + row["events"]
    often = sorted(met.items(), key=lambda pair: (-pair[1][0].events, str(pair[0])))
    others = [
        _shown(other) | tally.json() | {"kinds": by, **directions[other]}
        for other, (tally, by) in often[:most]
    ]
    members = await _rows(
        conn,
        """SELECT name,identity FROM viewer.entity WHERE name=(
        SELECT name FROM viewer.entity WHERE identity=%(who)s) ORDER BY identity""",
        {"who": str(who)},
    )
    same = await _rows(
        conn,
        "SELECT DISTINCT scheme,value FROM party WHERE value=%(value)s AND scheme<>%(scheme)s ORDER BY scheme LIMIT 20",
        {"scheme": who.scheme, "value": who.value},
    )
    twins = [_shown(Identity(row["scheme"], row["value"])) for row in same]
    shown = _shown(who)
    await _name(conn, [shown, *others, *twins])
    frames = kinds["frame"].events if "frame" in kinds else 0
    routine = max(0, frames - await reader.edited())
    return {
        "identity": shown,
        "entity": members[0]["name"] if members else None,
        "members": [_shown(Identity.parse(row["identity"])) for row in members],
        "marker": paging._seal(paging._Place(reader.marker)),
        **total.json(),
        "routine": routine,
        "hourly": hourly,
        "roles": roles.get((), {}),
        "kinds": [
            {"kind": kind, **tally.json(), "roles": roles[(kind,)], "parts": [
                {"what": what, **part.json(), "roles": roles[(kind, what)]}
                for (of, what), part in sorted(parts.items(), key=lambda pair: -pair[1].events)
                if of == kind
            ]}
            for kind, tally in sorted(kinds.items(), key=lambda pair: -pair[1].events)
        ],
        "met": others,
        "met_count": len(met),
        "same_number": twins,
        "state": reader.state,
    }  # fmt: skip


def _given(request: Request) -> tuple[Identity, Filter]:
    asked = request.query_params
    text = asked.get("id", "")
    who = Identity.parse(text)
    if len(text) > 500 or any("\x00" in part for part in (who.scheme, who.network, who.value)):
        raise Problem("bad_identity", "Give an identity of up to 500 characters.")
    times = {name: asked[name] for name in ("from", "to") if asked.get(name)}
    return who, Filter.read(times)


async def show(request: Request) -> JSONResponse:
    """Count all that one identity did, by kind and role, and with whom. "from" and "to" are times.

    With the "marker" of a page of the search, the numbers are of the list that this page began.
    "most" is how many others to name. Of these, "met_count" is the full number.
    """
    who, given = _given(request)
    zone = request.query_params.get("zone")
    clock = civil.read_zone(zone) if zone is not None else None
    text = request.query_params.get("most", "20")
    if not (text.isascii() and text.isdigit() and len(text) < 10):
        raise Problem("bad_number", "most must be a whole number.")
    async with tables(request.app.state.db.read()) as conn:
        await _there(conn)
        found = await one(
            conn, who, given, request.query_params.get("marker"), min(int(text), 1000), zone=clock
        )
        state = await refresh.status(conn, STEP)
    return JSONResponse(found | state | {"writable": bool(request.app.state.settings.edit_dsn)})


async def show_list(request: Request) -> JSONResponse:
    """List the identities that the owner named, or with "value" those that have this very number."""
    value = request.query_params.get("value")
    async with tables(request.app.state.db.read()) as conn:
        await _there(conn)
        found: list[Identity] = []
        if value is not None:
            rows = await conn.execute(
                "SELECT DISTINCT scheme,value FROM party WHERE lower(value)=lower(%s) ORDER BY 1,2 LIMIT %s",
                (value.strip(), _MOST + 1),
            )
            found = [Identity(*row) async for row in rows]
        else:
            rows = await conn.execute(
                "SELECT identity FROM viewer.name ORDER BY lower(name),identity LIMIT %s",
                (_MOST + 1,),
            )
            async for (text,) in rows:
                try:
                    who = Identity.parse(text)
                except Problem:
                    continue  # what is stored there is not checked by the database
                found.append(who)
        shown, state = await _listed(conn, list(dict.fromkeys(found))[:_MOST])
        age = await refresh.status(conn, STEP)
    return JSONResponse({"identities": shown, "more": len(found) > _MOST, "state": state, **age})


async def _now(conn: AsyncConnection, key: str, within: str) -> list[Row]:
    """Where an item is. One that a better decoder moved is found by the key that it had before."""
    found = (await ids.find(conn, key, within))["items"]
    if found:
        return found
    rows = await _rows(
        conn,
        """SELECT DISTINCT i.key,i.recording FROM (SELECT DISTINCT ON (key,recording) item
            FROM viewer.known_key WHERE left(key,length(%(key)s))=%(key)s
                AND (%(within)s::uuid IS NULL OR recording=%(within)s)
            ORDER BY key,recording,link IS NOT NULL,link DESC) k
        JOIN viewer.item i ON i.id=k.item""",
        {"key": key, "within": ids.recording(within) if within else None},
    )
    return [
        one
        for row in rows
        for one in (await ids.find(conn, row["key"], row["recording"].hex))["items"]
    ]


async def show_item(request: Request) -> JSONResponse:
    """List the identities that one item names, with their roles in it and all their items.

    "recording" says which item is meant if a key is in two recordings. Without it, "several" is true.
    """
    key = ids.item(request.path_params["key"])
    async with tables(request.app.state.db.read()) as conn:
        await _there(conn)
        places = await _now(conn, key, request.query_params.get("recording", ""))
        if not places:
            raise Problem("no_item", "This item is not in the search copy any more.", 404)
        if len(places) > 1:
            return JSONResponse({"several": True, "identities": []})
        rows = await _rows(
            conn,
            """SELECT p.scheme,p.value,array_agg(DISTINCT x.role ORDER BY x.role) AS roles
            FROM event e JOIN recording r ON r.id=e.recording_id JOIN event_party x ON x.event_id=e.id
            JOIN party p ON p.id=x.party_id
            WHERE e.uid=left(%(key)s,32)::uuid AND e.event_key=%(key)s AND r.uid=%(recording)s::uuid
            GROUP BY 1,2 ORDER BY 3,1,2 LIMIT 100""",
            places[0],
        )
        roles = {Identity(row["scheme"], row["value"]): row["roles"] for row in rows}
        shown, state = await _listed(conn, list(roles))
    return JSONResponse(
        {
            "several": False,
            "identities": [
                who | {"roles": role} for who, role in zip(shown, roles.values(), strict=True)
            ],
            "state": state,
        }
    )


async def show_entities(request: Request) -> JSONResponse:
    """List the owner's groups and their member identities, without counting their activity."""
    async with tables(request.app.state.db.read()) as conn:
        await _there(conn)
        rows = await conn.execute(
            "SELECT name,identity FROM viewer.entity ORDER BY lower(name),name,identity"
        )
        groups: dict[str, list[Row]] = {}
        async for name, text in rows:
            try:
                who = Identity.parse(text)
            except Problem:
                continue
            groups.setdefault(name, []).append(_shown(who))
        await _name(conn, [who for members in groups.values() for who in members])
    return JSONResponse(
        {
            "entities": [{"name": name, "members": members} for name, members in groups.items()],
            "writable": bool(request.app.state.settings.edit_dsn),
        }
    )


routes = [
    Route("/identities", show_list),
    Route("/identities/entities", show_entities),
    Route("/identities/one", show),
    Route("/identities/item/{key}", show_item),
]
