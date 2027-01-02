"""The page of one identity against a plain count of every item. All rows are invented."""

from __future__ import annotations

import json
import shutil
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from airsweeper.listen.nxdn import _fields
from airsweeper.viewer import migrate
from airsweeper.viewer.edits import backup
from airsweeper.viewer.refresh import identities as step
from tests.viewer import data
from tests.viewer.test_calls import group
from tests.viewer.test_edits import World, change, world
from tests.viewer.test_refresh import catch_up, faint, frames_for_many, get, load, remove, undo

pytest_plugins = ["tests.test_listen_search"]
__all__ = ["world"]

RADIO = "dmr-radio::EX-101"
SPAN: dict[str, Any] = {
    "from": "2025-10-26T00:20:00Z",
    "to": "2025-10-26T05:10:30Z",
}  # parts of two hours


def every_sort() -> data.Recording:
    """One radio in every sort of item, in words that the decoders use."""
    made = data.Recording(
        "sorts", "EX-Receiver-3", datetime(2025, 10, 26, 4, 30, tzinfo=UTC), data.TRUNKED
    )
    radio = {"scheme": "dmr-radio", "value": "EX-160"}
    other = {"scheme": "dmr-radio", "value": "EX-161"}
    says: list[tuple[str, dict[str, Any]]] = [
        ("status", {"type": "status"}),
        ("status", {"type": "CSBK", "service": "status", "status": 4}),
        ("control", {"type": "CSBK", "service": "site status"}),
        ("control", {"type": "CSBK", "registration_required": True}),
        ("registration", {"type": "CSBK", "service": "registration request"}),
        ("registration", {"type": "packet header", "action": "user deregistration"}),
        (
            "registration",
            {"type": "packet header", "application": "ARS", "action": "presence query"},
        ),
        ("control", {"type": "CSBK", "service": "years"}),  # not ARS
        ("text", {"type": "text", "text": "hello from EX"}),
    ]
    for i, (_, decoded) in enumerate(says):
        made.heard("example", 10 + i, decoded=decoded, parties=[{**radio, "role": "sender"}])
    place: dict[str, Any] = {"latitude": 0.1, "longitude": 0.1}
    for i, text in enumerate(({}, {"text": "here"})):
        decoded = {"type": "fix", **text}
        made.add("positions", "example", 60 + i, passed=True, check="example", decoded=decoded,
            parties=[{**radio, "role": "sender"}], **place)  # fmt: skip
    level = {"name": "voltage", "value": 7, "unit": "V", "party": radio}
    made.heard("example", 70, decoded={"type": "reading"},
        parties=[{**radio, "role": "device"}], measurements=[level])  # fmt: skip
    both = [
        {**radio, "role": "sender"},
        {**radio, "role": "receiver"},
        {**other, "role": "receiver"},
    ]
    made.heard("example", 80, decoded={"type": "state"}, parties=both)  # one item, two roles
    made.add("calls", "example", 90, seconds=2, status="ok", parties=both[1:])
    # On the very edges of the span below: the start counts and the end does not.
    made.heard("example", 2430, decoded={"type": "state"}, parties=both[:1])
    return made


WANTED = {
    ("message", "text"): 1, ("message", "text with position"): 1, ("frame", "position"): 1,
    ("frame", "registration"): 3, ("frame", "status"): 2, ("frame", "reading"): 1,
    ("frame", "control"): 5, ("call", "call"): 1,
}  # fmt: skip


@pytest.fixture
def full(world: World) -> Iterator[World]:
    for recording in (*data.recordings(), faint(), frames_for_many(), every_sort()):
        load(world, recording)
    catch_up(world)
    yield world


def ask(client: Any, path: str = "/one", status: int = 200, **params: Any) -> Any:
    reply = client.get("/api/v1/identities" + path, params=params)
    assert reply.status_code == status, reply.text
    return reply.json()


def everybody(world: World) -> list[str]:
    rows = world.pg.execute("SELECT scheme,value FROM radio.party ORDER BY 1,2")
    return [f"{scheme.replace('/', '%2F')}::{value.replace('/', '%2F')}" for scheme, value in rows]


def items(world: World) -> dict[int, tuple[datetime, str, defaultdict[str, set[str]]]]:
    """Every item with its time, its kind and the roles of all that it names."""
    found = {n: (t, kind, defaultdict(set)) for n, t, kind in world.pg.execute(
        "SELECT id,t,kind::text FROM radio.event")}  # fmt: skip
    for number, role, scheme, value in world.pg.execute(
        "SELECT event_id,role,scheme,value FROM radio.event_party JOIN radio.party ON id=party_id"
    ):
        found[number][2][f"{scheme}::{value}"].add(role)
    return found


def text(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def plain(world: World, who: str, start: str = "", end: str = "") -> dict[str, Any]:
    """What the page must say, counted here from every single item."""
    edges = [datetime.fromisoformat(one) if one else None for one in (start, end)]
    times, kinds, roles, by_kind, met = [], Counter(), Counter(), Counter(), defaultdict(list)
    for t, kind, named in items(world).values():
        if who not in named or (edges[0] and t < edges[0]) or (edges[1] and t >= edges[1]):
            continue
        times.append(t)
        kinds[kind] += 1
        for role in named[who]:
            roles[role] += 1
            by_kind[kind, role] += 1
        for other in named.keys() - {who}:
            met[other].append((t, kind))
    return {
        "events": len(times),
        "first": text(min(times)) if times else None,
        "last": text(max(times)) if times else None,
        "roles": dict(roles),
        "kinds": {kind: (n, {r: m for (k, r), m in by_kind.items() if k == kind}) for kind, n in kinds.items()},
        "met": {
            other: (len(all_), text(min(all_)[0]), text(max(all_)[0]), dict(Counter(k for _, k in all_)))
            for other, all_ in met.items()
        },
    }  # fmt: skip


def said(found: dict[str, Any]) -> dict[str, Any]:
    for one in found["kinds"]:  # the parts of a kind add up to it
        assert sum(part["events"] for part in one["parts"]) == one["events"]
        assert min(part["first"] for part in one["parts"]) == one["first"]
    assert found["met_count"] == len(found["met"])
    return {
        **{name: found[name] for name in ("events", "first", "last", "roles")},
        "kinds": {one["kind"]: (one["events"], one["roles"]) for one in found["kinds"]},
        "met": {
            one["id"]: (one["events"], one["first"], one["last"], one["kinds"])
            for one in found["met"]
        },
    }


def _upgrade_contacts(world: World, late: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # Install the other migration first. Seed its former layout with a real recording's
    # contacts and completed work. The later release must notice the missing projection.
    prior = shutil.copytree(
        migrate._FOLDER, world.folder / "prior", ignore=shutil.ignore_patterns(late + ".sql")
    )
    pg = world.pg
    pg.execute("DROP SCHEMA viewer_derived CASCADE")
    with monkeypatch.context() as patch:
        patch.setattr(migrate, "_FOLDER", prior)
        migrate.migrate(world.settings)
    pg.execute("""INSERT INTO viewer_derived.identity(scheme,value)
        SELECT DISTINCT scheme,value FROM radio.party""")
    pg.execute("""INSERT INTO viewer_derived.met_hour
        (recording,hour,identity,other,kind,events,first_t,last_t)
        SELECT r.uid,date_trunc('hour',e.t),a.id,b.id,'frame',count(*),min(e.t),max(e.t)
        FROM radio.recording r JOIN radio.event e ON e.recording_id=r.id
        CROSS JOIN viewer_derived.identity a CROSS JOIN viewer_derived.identity b
        WHERE a.id<>b.id GROUP BY 1,2,3,4""")
    pg.execute("""INSERT INTO viewer_derived.loaded(step,recording,stamp,failed,retry)
        SELECT step,uid,'prior','prior',now() + interval '1 day' FROM radio.recording
        CROSS JOIN (VALUES ('parties'),('identities')) x(step)""")
    pg.execute("INSERT INTO viewer_derived.refreshed(step) VALUES ('parties'),('identities')")
    ledger = "SELECT name,checksum FROM viewer_derived.migration"
    before = set(pg.execute(ledger))
    assert migrate.migrate(world.settings) == [late]
    assert before < set(pg.execute(ledger))
    assert migrate.migrate(world.settings) == []
    assert not pg.execute("""SELECT FROM viewer_derived.loaded WHERE step IN ('parties','identities')
        AND (stamp IS NOT NULL OR failed IS NOT NULL OR retry IS NOT NULL)""").fetchall()
    assert not pg.execute(
        "SELECT FROM viewer_derived.refreshed WHERE step IN ('parties','identities')"
    ).fetchall()


@pytest.mark.parametrize("late", [None, "0085_directional-met-hour", "0089_conversation-progress"])
def test_contact_install_order(
    world: World, late: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = data.Recording("networks", "EX-Receiver", datetime(2025, 1, 1, tzinfo=UTC), data.TRUNKED)
    for second, (network, source, target) in enumerate(
        (
            ("first", "sender", "receiver"),
            ("second", "sender", "receiver"),
            ("first", "source", "destination"),
            ("third", "receiver", "sender"),
        ),
        1,
    ):
        made.heard("dmr", second, decoded={"type": "status", "network": network}, parties=[
            {"scheme": "dmr-radio", "value": "EX-A", "role": source},
            {"scheme": "dmr-radio", "value": "EX-B", "role": target},
        ])  # fmt: skip
    load(world, made)
    pg = world.pg
    assert pg.execute("SELECT count(*) FROM radio.party").fetchone() == (6,)
    if late:
        _upgrade_contacts(world, late, monkeypatch)
    client = world.browser()
    who = "dmr-radio::EX-A"
    change(client, "entity", "Workshop", subject=who)
    direct = ask(client, id=who)
    catch_up(world)
    found = ask(client, id=who)
    assert found["state"] == "exact" and not found["loading"]
    assert found["entity"] == "Workshop" and found["events"] == 4
    assert found["met"] == direct["met"]
    [edge] = found["met"]
    assert (edge["id"], edge["sent"], edge["received"], edge["events"]) == (
        "dmr-radio::EX-B",
        3,
        1,
        4,
    )
    assert (
        pg.execute("""SELECT roles,other_roles,events,directed FROM viewer_derived.met_hour m
        JOIN viewer_derived.identity i ON i.id=m.identity WHERE i.value='EX-A' ORDER BY roles""").fetchall()
        == [
            (["receiver"], ["sender"], 1, 0),
            (["sender"], ["receiver"], 2, 2),
            (["source"], ["destination"], 1, 1),
        ]
    )
    pairs = get(client, "pairs", **{"from": "2025-01-01T00:00:00Z", "to": "2025-01-01T01:00:00Z"})[
        "pairs"
    ]
    assert [(p["from"]["id"], p["events"], p["first"], p["last"]) for p in pairs] == [
        (who, 3, "2025-01-01T00:00:01.000000Z", "2025-01-01T00:00:03.000000Z"),
        ("dmr-radio::EX-B", 1, "2025-01-01T00:00:04.000000Z", "2025-01-01T00:00:04.000000Z"),
    ]
    params = {"filter": json.dumps({"identities": [{"id": who}], "routine": True})}
    assert len(client.get("/api/v1/search", params=params).json()["items"]) == 4


@pytest.mark.parametrize("late", [None, "0085_directional-met-hour", "0089_conversation-progress"])
def test_public_event_roles_combined(
    world: World, late: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Roles from two networks form one public meeting, in either migration order."""
    made = data.Recording("roles", "EX-Receiver", datetime(2025, 1, 1, tzinfo=UTC), data.TRUNKED)
    for second, roles in enumerate(
        (
            ("sender", "source", "group", "destination"),
            ("sender", "sender", "group", "group"),
            ("receiver", "destination", "sender", "source"),
        ),
        1,
    ):
        parties = [
            {"scheme": scheme, "value": "EX-A", "network": network, "role": role}
            for scheme, pair in (("dmr-radio", roles[:2]), ("dmr-group", roles[2:]))
            for network, role in zip(("one", "two"), pair, strict=True)
        ]
        made.heard("dmr", second, decoded={"type": "status"}, parties=parties)
    load(world, made)
    assert world.pg.execute("SELECT count(*) FROM radio.event_party").fetchone() == (12,)
    if late:
        _upgrade_contacts(world, late, monkeypatch)
    client = world.browser()

    def meetings(**params: Any) -> list[dict[str, Any]]:
        result = ask(client, id="dmr-radio::EX-A", **params)
        assert result["events"] == 3
        assert result["roles"] == {"sender": 2, "source": 1, "receiver": 1, "destination": 1}
        [peer] = result["met"]
        assert peer["id"] == "dmr-group::EX-A"
        assert (peer["events"], peer["sent"], peer["received"], peer["undirected"]) == (3, 2, 1, 0)
        return [peer]

    direct = meetings()
    catch_up(world)
    assert meetings() == direct
    assert meetings(to="2025-01-01T00:00:04Z") == direct
    stored = world.pg.execute("""SELECT roles,other_roles,events,directed FROM viewer_derived.met_hour m
        JOIN viewer_derived.identity i ON m.identity=i.id WHERE i.scheme='dmr-radio' ORDER BY roles""")
    assert stored.fetchall() == [
        (["destination", "receiver"], ["sender", "source"], 1, 0),
        (["sender"], ["group"], 1, 1),
        (["sender", "source"], ["destination", "group"], 1, 1),
    ]
    pairs = get(client, "pairs", **{"from": "2025-01-01T00:00:00Z", "to": "2025-01-01T01:00:00Z"})[
        "pairs"
    ]
    assert [(p["from"]["id"], p["events"]) for p in pairs] == [
        ("dmr-radio::EX-A", 2),
        ("dmr-group::EX-A", 1),
    ]


def test_entity_membership_survives_backup_and_undo(full: World) -> None:
    client = full.browser()
    other = "nxdn-radio::EX-101"
    change(client, "entity", "North workshop", subject=RADIO)
    made = change(client, "entity", "North workshop", subject=other)
    change(client, "entity", "Elsewhere", subject=other, was=None, status=409)
    dsn = full.settings.edit_dsn
    saved = backup.write(dsn, full.folder)
    full.pg.execute("DROP SCHEMA viewer CASCADE")
    migrate.command(full.settings, "restore", saved)
    client = full.browser()
    station = ask(client, id=RADIO)
    assert station["entity"] == "North workshop"
    assert [one["id"] for one in station["members"]] == [RADIO, other]
    undo(client, made)
    assert ask(client, id=other)["entity"] is None
    assert [one["id"] for one in ask(client, id=RADIO)["members"]] == [RADIO]


def test_every_number_of_every_identity(full: World) -> None:
    client = full.browser()
    who = everybody(full)
    assert len(who) > 50
    for one in who:
        found = ask(client, id=one, most=1000)
        assert (found["state"], found["loading"]) == ("exact", False)
        assert said(found) == plain(full, one), one
    for one in ("dmr-radio::EX-160", "dmr-group::EX-TG8", "dmr-radio::EX-1", RADIO):
        found = ask(client, id=one, most=1000, **SPAN)
        assert said(found) == plain(full, one, SPAN["from"], SPAN["to"]), one
    # The span really leaves something out: the item on its end.
    every = ask(client, id="dmr-radio::EX-160")["events"]
    assert ask(client, id="dmr-radio::EX-160", **SPAN)["events"] == every - 1


def test_the_radio_with_eight_ordinary_and_26_routine_items(full: World) -> None:
    client = full.browser()
    found = ask(client, id=RADIO)
    ordinary, routine = (
        data.EXPECTED["EX-101 ordinary items"],
        data.EXPECTED["EX-101 routine items"],
    )
    assert (found["events"], found["routine"]) == (ordinary + routine, routine) == (34, 26)
    parts = {part["what"]: part["events"] for one in found["kinds"] for part in one["parts"]}
    assert parts == {"call": 5, "text": 3, "registration": 26}
    [group] = found["met"]
    assert (group["id"], group["events"]) == ("dmr-group::EX-TG8", 34)
    assert (group["sent"], group["received"], group["undirected"]) == (34, 0, 0)
    full.pg.execute("UPDATE viewer_derived.loaded SET stamp=NULL WHERE step=%s", (step.STEP,))
    reverse = ask(client, id=group["id"], most=1000)["met"]
    pair = next(edge for edge in reverse if edge["id"] == RADIO)
    assert (pair["sent"], pair["received"], pair["undirected"]) == (0, 34, 0)
    # The same number on another system is another identity.
    assert [one["id"] for one in found["same_number"]] == ["nxdn-radio::EX-101"]
    other = ask(client, id="nxdn-radio::EX-101")
    assert (other["events"], [one["id"] for one in other["met"]]) == (1, ["nxdn-group::EX-TG7"])
    assert found["identity"]["network"] is None


def test_the_sorts_of_items(full: World) -> None:
    client = full.browser()
    found = ask(client, id="dmr-radio::EX-160")
    parts = {(k["kind"], p["what"]): p["events"] for k in found["kinds"] for p in k["parts"]}
    assert parts == WANTED
    # An item that names it in two roles is one item.
    assert sum(found["roles"].values()) == found["events"] + 1
    edge: dict[str, Any] = {"from": "2025-10-26T05:10:30Z", "to": "2025-10-26T05:10:31Z"}
    assert ask(client, id="dmr-radio::EX-160", **edge)["events"] == 1
    assert ask(client, id="dmr-radio::EX-160", to=edge["from"])["events"] == found["events"] - 1


@pytest.mark.parametrize("worker", [False, True], ids=["counted directly", "read by the worker"])
def test_the_words_of_each_decoder(world: World, worker: bool) -> None:
    """The numbers are the same from the items and from the hourly tables."""
    rate = {"measurements": [{"name": "symbol_rate", "value": 4800, "unit": "Bd"}]}
    nxdn = [_fields(bytes([code, 0, 0, 0, 1, 0, 2, 0, 0, 0])) for code in (0x30, 0x31, 0x32, 0x33)]
    nxdn += [_fields(bytes([1, 0, 0, 0, 1, 0, 2, 0, 0, 0]))]  # a voice call
    assert [one and one["type"] for one in nxdn] == [
        "status-inquiry", "status-answer", "status", "status-response", "voice-call",
    ]  # fmt: skip
    says: list[tuple[str, dict[str, Any]]] = [
        *(("nxdn-data", {**(one or {}), **rate}) for one in nxdn),
        ("tetra", {"type": "broadcast-status", "status": 1}),
        ("dmr-data", {"type": "status or precoded", "status": 1}),
        ("dmr-data", {"type": "response", "status": 1}),  # whether a packet arrived
        ("dmr-data", {"type": "CSBK", "service": "site status", **rate}),
        ("dmr-data", {"type": "short link control", "service": "repeater status"}),
        ("lorawan", {"type": "PHY frame", "message_type": "join-request"}),
        ("lorawan", {"type": "PHY frame", "message_type": "rejoin-request"}),
        ("nxdn-data", {"type": "scch", "message": "registration", **rate}),
    ]
    made = data.Recording(
        "words", "EX-Receiver-3", datetime(2025, 10, 26, 4, 30, tzinfo=UTC), data.TRUNKED
    )
    radio = [{"scheme": "nxdn-radio", "value": "EX-170", "role": "sender"}]
    for i, (mode, decoded) in enumerate(says):
        made.heard(mode, 10 + i, decoded={**decoded, "parties": radio})
    load(world, made)
    if worker:
        catch_up(world)
    found = ask(world.browser(), id="nxdn-radio::EX-170")
    assert (found["state"], found["loading"]) == ("exact", not worker)
    [frames] = found["kinds"]
    parts = {part["what"]: part["events"] for part in frames["parts"]}
    assert parts == {"status": 6, "registration": 3, "reading": 2, "control": 2}


def test_the_same_numbers_as_the_search(full: World) -> None:
    client = full.browser()
    [(key, uid)] = full.pg.execute(
        """SELECT e.event_key,r.uid FROM radio.event e JOIN radio.recording r ON r.id=e.recording_id
        JOIN radio.event_party x ON x.event_id=e.id JOIN radio.party p ON p.id=x.party_id
        WHERE p.scheme='dmr-radio' AND p.value='EX-101' AND e.kind='frame' ORDER BY e.t LIMIT 1"""
    )
    change(client, "tag", True, items=[{"key": key, "recording": uid.hex}], tag="odd")
    t = sorted(t for t, _, named in items(full).values() if RADIO in named)
    part: dict[str, Any] = {"from": text(t[3]), "to": text(t[-5])}
    for times in (part, {}):
        given = {"q": "", "filter": json.dumps({"identities": [{"id": RADIO}], **times})}
        page = client.get("/api/v1/search", params=given).json()
        count = [
            client.get("/api/v1/search/count", params={**given, "marker": page["marker"], **more})
            for more in ({}, {"routine": 1})
        ]
        shown, hidden = [one.json()["count"] for one in count]
        found = ask(client, id=RADIO, marker=page["marker"], **times)
        assert (found["events"], found["routine"]) == (shown + hidden, hidden)
        assert found["marker"] == page["marker"]
        assert shown and hidden
    assert (shown, hidden) == (9, 25)  # an edited frame is an ordinary item


def test_numbers_before_the_worker_and_up_to_the_marker(full: World) -> None:
    client = full.browser()
    trunk, overlap = data.recordings()[1:3]
    one = "dmr-group::EX-TG7"
    before = ask(client, id=one, most=1000)
    # The worker has not read this load. What it had read is not used, and nothing is lost.
    late = data.Recording("late-two", "EX-Receiver-1", datetime(2025, 10, 26, 7, tzinfo=UTC), data.TRUNKED,
        rows=[])  # fmt: skip
    late.add("calls", "dmr", 5, source="EX-199", talkgroup="EX-TG7", seconds=3, status="ok")
    load(full, late)
    now = ask(client, id=one, most=1000)
    assert (now["state"], now["loading"], now["events"]) == ("exact", True, before["events"] + 1)
    assert said(now) == plain(full, one)
    listed = ask(client, id=one, most=1000, marker=before["marker"])
    assert said(listed) == said(before)
    catch_up(full)
    assert said(ask(client, id=one, most=1000, marker=before["marker"])) == said(before)
    # A recording that is loaded again with fewer items, and one that has gone.
    half = data.Recording(
        trunk.name, trunk.receiver, trunk.start, trunk.centre, rows=trunk.rows[::2]
    )
    load(full, half, "2")
    remove(full, overlap.name)
    changed = plain(full, one)
    assert 0 < changed["events"] < before["events"]
    assert said(ask(client, id=one, most=1000)) == changed
    catch_up(full)
    assert said(ask(client, id=one, most=1000)) == changed
    gone = ask(client, id=RADIO)
    assert (gone["events"], gone["first"], gone["kinds"], gone["met"]) == (0, None, [], [])


def test_numbers_that_cannot_be_exact_say_so(full: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from airsweeper.viewer.api import identities

    client = full.browser()
    before = ask(client, id="dmr-group::EX-TG7")
    load(full, data.Recording("quiet", "EX-Receiver-1", datetime(2025, 10, 26, 8, tzinfo=UTC),
        data.TRUNKED, rows=data.recordings()[1].rows[:1]))  # fmt: skip
    # Reading the new recording takes longer than there is time for.
    monkeypatch.setattr(identities, "WHAT", f"(pg_sleep(9)::text||{step.WHAT})")
    monkeypatch.setattr(identities, "_NEW_SECONDS", 0.2)
    found = ask(client, id="dmr-group::EX-TG7")
    assert (found["state"], found["loading"], found["events"]) == ("stale", True, before["events"])


def test_names_and_equal_numbers(full: World) -> None:
    client = full.browser()
    assert ask(client, "")["identities"] == []
    change(client, "name", "Gate two", subject="nxdn-radio::EX-101")
    change(client, "name", "Bus depot", subject=RADIO)
    change(client, "name", "Never heard", subject="dmr-radio::EX-999")
    full.pg.execute("INSERT INTO viewer.edit VALUES('name','no identity','owner',NULL,'\"x\"')")
    found = ask(client, "")
    assert [(one["name"], one["id"], one["events"]) for one in found["identities"]] == [
        ("Bus depot", RADIO, 34), ("Gate two", "nxdn-radio::EX-101", 1),
        ("Never heard", "dmr-radio::EX-999", 0),
    ]  # fmt: skip
    two = ask(client, "", value="ex-101")["identities"]
    assert [(one["id"], one["events"]) for one in two] == [(RADIO, 34), ("nxdn-radio::EX-101", 1)]
    assert ask(client, "", value="EX-10")["identities"][0]["value"] == "EX-10"
    page = ask(client, id="dmr-group::EX-TG8")
    assert "Bus depot" in [one["name"] for one in page["met"]]
    assert ask(client, id=RADIO)["identity"]["name"] == "Bus depot"


def test_the_identities_of_an_item(full: World) -> None:
    client = full.browser()
    rows = full.pg.execute(
        """SELECT e.event_key,r.uid FROM radio.event e JOIN radio.recording r ON r.id=e.recording_id
        JOIN radio.event_party x ON x.event_id=e.id JOIN radio.party p ON p.id=x.party_id
        WHERE p.scheme='dmr-radio' AND p.value='EX-101' ORDER BY e.t LIMIT 1"""
    )
    [(key, uid)] = rows
    for params in ({}, {"recording": uid.hex}):
        found = ask(client, f"/item/{key}", **params)
        assert [(one["id"], one["roles"]) for one in found["identities"]] == [
            ("dmr-group::EX-TG8", ["group"]), (RADIO, ["sender"]),
        ]  # fmt: skip
        assert found["identities"][1]["events"] == 34
        for one in found["identities"]:
            assert (
                one["events"]
                == ask(client, id=one["id"])["events"]
                == plain(full, one["id"])["events"]
            )
    # A better decoder gives it another key. The link from before still works.
    change(client, "favourite", True, items=[{"key": key, "recording": uid.hex}])
    new = key[::-1]
    full.pg.execute(
        "UPDATE radio.event SET event_key_bytes=decode(%s,'hex'),uid=left(%s,32)::uuid WHERE event_key=%s",
        (new, new, key),
    )
    ask(client, f"/item/{key}", status=404)
    full.pg.execute(
        """WITH one AS (UPDATE viewer.item SET key=%s WHERE key=%s RETURNING id), made AS (
            INSERT INTO viewer.change_set(source,edit) VALUES('worker','{}') RETURNING seq)
        INSERT INTO viewer.change(change_set,kind,subject,source,item,before,result)
        SELECT seq,'link','','worker',id,jsonb_build_object('key',%s::text,'recording',%s::text),'done'
        FROM one,made""",
        (new, key, key, str(uid)),
    )
    assert ask(client, f"/item/{key}")["identities"][1]["id"] == RADIO
    ask(client, "/item/abc", status=400)
    ask(client, "/item/" + "0" * 64, status=404)


def test_directory_directions_and_networks(world: World) -> None:
    made = data.Recording(
        "directory", "EX-Receiver", datetime(2025, 1, 1, tzinfo=UTC), data.TRUNKED
    )
    for second, (mode, scheme, sender, recipient) in enumerate(
        (
            ("ysf", "ysf-radio", "source_id", "destination_id"),
            ("ysf", "callsign", "uplink", "downlink"),
            ("ramses2", "ramses2", "address-0", "address-1"),
        ),
        1,
    ):
        made.heard(
            mode,
            second,
            decoded={"type": "example"},
            parties=[
                {"scheme": scheme, "value": "EX-TX", "role": sender},
                {"scheme": scheme, "value": "EX-RX", "role": recipient},
            ],
        )
    for second, network in enumerate(("example-one", "example-two"), 4):
        made.heard(
            "meshtastic",
            second,
            decoded={"type": "example"},
            parties=[
                {"scheme": "meshtastic", "network": network, "value": "EX-TX", "role": "sender"},
                {"scheme": "meshtastic", "network": network, "value": "EX-RX", "role": "receiver"},
            ],
        )
    load(world, made)
    client = world.browser()
    span = {"from": "2025-01-01T00:00:00Z", "to": "2025-01-01T01:00:00Z"}

    def heard() -> None:
        for scheme in ("ysf-radio", "callsign", "ramses2"):
            [peer] = ask(client, id=f"{scheme}::EX-TX")["met"]
            assert peer["sent"] == 1, "The identity directory lost the sender role"

    heard()  # before the worker reads the recording
    catch_up(world)
    heard()
    assert {(p["from"]["id"], p["to"]["id"]) for p in get(client, "pairs", **span)["pairs"]} == {
        (f"{scheme}::EX-TX", f"{scheme}::EX-RX")
        for scheme in ("ysf-radio", "callsign", "ramses2", "meshtastic")
    }
    who = "meshtastic:example-one:EX-TX"
    change(client, "name", "Invented sender", subject=who)
    assert ask(client, id=who)["events"] == 1
    assert ask(client, id="meshtastic::EX-TX")["events"] == 2
    assert ask(client, id="meshtastic:not-present:EX-TX")["events"] == 0
    [listed] = get(client, "identities", identity=who, **span)["identities"]
    assert listed["identity"]["id"] == who and listed["events"] == 1
    assert listed["identity"]["name"] == "Invented sender"
    [pair] = get(client, "pairs", identity=who, **span)["pairs"]
    assert (pair["from"]["id"], pair["to"]["id"], pair["events"]) == (
        who,
        "meshtastic:example-one:EX-RX",
        1,
    )


def test_scoped_pairs_keep_same_value_across_networks(world: World) -> None:
    made = data.Recording(
        "cross-network-pair", "EX-Receiver", datetime(2025, 1, 1, tzinfo=UTC), data.TRUNKED
    )
    made.heard(
        "dmr",
        1,
        decoded={"type": "control"},
        parties=[
            {"scheme": "dmr-radio", "network": "one", "value": "EX-A", "role": "sender"},
            {"scheme": "dmr-radio", "network": "three", "value": "EX-A", "role": "receiver"},
        ],
    )
    load(world, made)
    catch_up(world)
    client = world.browser()
    span = {"from": "2025-01-01T00:00:00Z", "to": "2025-01-01T01:00:00Z"}
    assert get(client, "pairs", **span)["pairs"] == []
    [pair] = get(client, "pairs", identity="dmr-radio:one:EX-A", **span)["pairs"]
    assert (pair["from"]["id"], pair["to"]["id"], pair["events"]) == (
        "dmr-radio:one:EX-A",
        "dmr-radio:three:EX-A",
        1,
    )
    trunked = client.get(
        "/api/v1/trunked/summary",
        params={"view": "pairs", "radio": "dmr-radio:one:EX-A"},
    )
    assert trunked.status_code == 200, trunked.text
    [tpair] = trunked.json()["rows"]
    assert (tpair["from"]["id"], tpair["to"]["id"], tpair["events"]) == (
        "dmr-radio:one:EX-A",
        "dmr-radio:three:EX-A",
        1,
    )


def test_directory_keeps_ysf_endpoints_ahead_of_relays(world: World) -> None:
    made = data.Recording("relays", "EX-Receiver", datetime(2025, 1, 1, tzinfo=UTC), data.TRUNKED)
    made.heard(
        "ysf",
        1,
        decoded={"type": "example"},
        parties=[
            {"scheme": "callsign", "value": value, "role": role}
            for value, role in (
                ("EX-End-A", "source"),
                ("EX-End-B", "destination"),
                ("EX-Hop-A", "uplink"),
                ("EX-Hop-B", "downlink"),
            )
        ],
    )
    load(world, made)
    catch_up(world)
    [pair] = get(
        world.browser(), "pairs", **{"from": "2025-01-01T00:00Z", "to": "2025-01-01T01:00Z"}
    )["pairs"]
    assert (pair["from"]["value"], pair["to"]["value"], pair["events"]) == (
        "EX-End-A",
        "EX-End-B",
        1,
    )


def test_directory_filters_and_airtime(world: World) -> None:
    made = data.Recording(
        "directory-filters", "EX-Receiver", datetime(2025, 1, 1, tzinfo=UTC), 150_000_000
    )
    for second, value, freq, length in (
        (10, "EX-One", 150_002_000, 2),
        (20, "EX-Two", 150_003_000, 3),
        (30, "EX-Two", 150_003_000, 4),
        (3600, "EX-Too-late", 150_020_000, 5),
    ):
        made.add(
            "calls",
            "dmr",
            second,
            frequency_hz=freq,
            source=value,
            talkgroup="EX-Group",
            seconds=length,
            status="ok",
        )
    load(world, made)
    catch_up(world)
    client = world.browser()
    change(client, "name", "Invented desk", subject="dmr-radio::EX-One")
    change(client, "entity", "Invented group", subject="dmr-radio::EX-One")
    assert ask(client, "/entities")["entities"][0]["members"][0]["name"] == "Invented desk"
    span = {"from": "2025-01-01T00:00:00Z", "to": "2025-01-01T01:00:00Z"}
    options = {"scheme": "dmr-radio", "role": "sender", "order": "first", "limit": 1}
    first = get(client, "identities", **span, **options)
    assert first["more"] and first["identities"][0]["identity"]["value"] == "EX-One"
    again = get(client, "identities", **span, **options, offset=1)
    assert not again["more"] and again["identities"][0]["identity"]["value"] == "EX-Two"
    for named, query, values in [
        ("yes", "desk", ["EX-One"]),
        ("no", "two", ["EX-Two"]),
        ("no", "desk", []),
    ]:
        reply = get(client, "identities", **span, **options, named=named, q=query)
        assert [row["identity"]["value"] for row in reply["identities"]] == values
    assert get(client, "identities", **span, scheme="dmr-radio", role="group")["identities"] == []
    pair = get(client, "pairs", **span, order="first", limit=1)["pairs"][0]
    assert (pair["from"]["value"], pair["to"]["value"], pair["calls"]) == ("EX-One", "EX-Group", 1)

    params = {"low": 150_000_000, "high": 150_003_000, "directory": "yes"}
    shown = get(client, "channels", **params)
    [channel] = shown["channels"]
    assert (channel["freq_hz"], channel["events"], channel["seconds"]) == (150_002_000, 1, 2)
    assert channel["recording"] and channel["key"]
    assert shown["activity_mhz"] == [{"freq_mhz": 150, "type": "dmr", "seconds": 14}]
    params["high"] = 150_004_000
    exact = get(client, "channels", **params, order="airtime")["channels"]
    assert [row["freq_hz"] for row in exact] == [150_003_000, 150_002_000]
    [combined] = get(client, "channels", **params, raster=6250)["channels"]
    assert (combined["freq_hz"], combined["seconds"], combined["events"]) == (150_000_000, 9, 3)


def test_wrong_requests(full: World) -> None:
    client = full.browser()
    for params in (
        {}, {"id": "EX-101"}, {"id": "dmr-radio:net%00:EX-101"}, {"id": RADIO, "from": "yesterday"},
        {"id": RADIO, "from": SPAN["to"], "to": SPAN["from"]}, {"id": RADIO, "most": "x"},
        {"id": "a::b%00"},
    ):  # fmt: skip
        ask(client, status=400, **params)
    assert ask(client, status=410, id=RADIO, marker="abc")["error"]["code"] == "list_expired"


def test_scoped_talkgroups_are_distinct_and_named_independently(world: World) -> None:
    made = data.Recording(
        "ex-scoped-talkgroups", "EX-Receiver-1", datetime(2025, 10, 26, 5, tzinfo=UTC), data.TRUNKED
    )
    group = {"talkgroup": "EX-TG1", "source": "EX-Handset", "group": True}
    made.heard("dmr", 1, frequency_hz=data.TRUNKED,
        decoded={"type": "control", **group, "system": 72, "colour": 4})  # fmt: skip
    made.heard("dmr", 2, frequency_hz=data.TRUNKED + 12_500,
        decoded={"type": "control", **group, "system": 73, "colour": 5})  # fmt: skip
    load(world, made)
    catch_up(world)
    client = world.browser()
    rows = world.pg.execute(
        """SELECT scheme,network,value FROM radio.party
        WHERE scheme='dmr-group' AND value='EX-TG1' ORDER BY network"""
    ).fetchall()
    assert rows == [("dmr-group", "sys:72", "EX-TG1"), ("dmr-group", "sys:73", "EX-TG1")]
    north = "dmr-group:sys%3A72:EX-TG1"
    south = "dmr-group:sys%3A73:EX-TG1"
    change(client, "name", "North", subject=north)
    change(client, "name", "South", subject=south)
    catch_up(world)
    for identity, name in ((north, "North"), (south, "South")):
        page = ask(client, id=identity)
        assert page["identity"]["id"] == identity
        assert page["identity"]["name"] == name
        assert page["identity"]["network"] in ("sys:72", "sys:73")
        assert page["events"] == 1

    def search(**params):
        reply = client.get("/api/v1/search", params={"filter": json.dumps(params)})
        assert reply.status_code == 200, reply.text
        return reply.json()["items"]

    assert len(search(identities=[{"id": north}], routine=True)) == 1
    assert len(search(identities=[{"id": south}], routine=True)) == 1
    assert len(search(identities=[{"id": "dmr-group::EX-TG1"}], routine=True)) == 2
    by_name = client.get(
        "/api/v1/search", params={"q": "North", "filter": json.dumps({"routine": True})}
    )
    assert by_name.status_code == 200, by_name.text
    assert len(by_name.json()["items"]) == 1


def test_disjoint_scoped_identity_filters_count_zero(world: World) -> None:
    made = data.Recording(
        "ex-disjoint-scoped", "EX-Receiver-1", datetime(2025, 10, 26, 5, tzinfo=UTC), data.TRUNKED
    )
    group = {"talkgroup": "EX-TG1", "source": "EX-Handset", "group": True}
    made.heard("dmr", 1, frequency_hz=data.TRUNKED,
        decoded={"type": "control", **group, "system": 72, "colour": 4})  # fmt: skip
    made.heard("dmr", 2, frequency_hz=data.TRUNKED + 12_500,
        decoded={"type": "control", **group, "system": 73, "colour": 5})  # fmt: skip
    load(world, made)
    catch_up(world)
    client = world.browser()
    north = "dmr-group:sys%3A72:EX-TG1"
    south = "dmr-group:sys%3A73:EX-TG1"
    given = {"identities": [{"id": north}, {"id": south}], "routine": True}
    page = client.get("/api/v1/search", params={"filter": json.dumps(given)})
    assert page.status_code == 200, page.text
    assert page.json()["items"] == []
    count = client.get("/api/v1/search/count", params={"filter": json.dumps(given)})
    assert count.status_code == 200, count.text
    assert count.json() == {"count": 0, "state": "exact", "after": None}


def test_scoped_identity_usage_deduplicates_tuning_copies(world: World) -> None:
    made = data.Recording(
        "ex-scoped-copies",
        "EX-Receiver-1",
        datetime(2025, 10, 26, 5, tzinfo=UTC),
        data.TRUNKED,
    )
    decoded = {
        "type": "call",
        "talkgroup": "EX-TG1",
        "source": "EX-Handset",
        "group": True,
        "system": 72,
        "colour": 4,
    }
    for offset, snr in ((0, 9), (400, 21), (900, 12)):
        made.add(
            "calls",
            "dmr",
            1,
            4,
            source="EX-Handset",
            seconds=3,
            status="ok",
            file=f"ex-scoped-copy-{offset}.mp3",
            frequency_hz=data.TRUNKED + offset,
            snr_db=snr,
            decoded=decoded,
        )
    load(world, made)
    group(world)
    catch_up(world)
    client = world.browser()
    scoped = "dmr-group:sys%3A72:EX-TG1"
    given = {"identities": [{"id": scoped}], "routine": True}
    params = {"filter": json.dumps(given)}
    reply = client.get("/api/v1/search", params=params)
    assert reply.status_code == 200, reply.text
    assert len(reply.json()["items"]) == 1
    count = client.get("/api/v1/search/count", params=params)
    assert count.status_code == 200, count.text
    assert count.json()["count"] == 1
    listing = client.get("/api/v1/search/identities", params=params)
    assert listing.status_code == 200, listing.text
    [identity] = listing.json()["identities"]
    assert [use["events"] for use in identity["uses"]] == [1]


def test_scoped_search_falls_back_to_unscoped_saved_name(world: World) -> None:
    made = data.Recording(
        "ex-scoped-fallback", "EX-Receiver-1", datetime(2025, 10, 26, 6, tzinfo=UTC), data.TRUNKED
    )
    made.heard(
        "dmr",
        1,
        frequency_hz=data.TRUNKED,
        decoded={
            "type": "control",
            "talkgroup": "EX-TG2",
            "group": True,
            "system": 72,
            "colour": 4,
        },
    )  # fmt: skip
    load(world, made)
    catch_up(world)
    client = world.browser()
    scoped = "dmr-group:sys%3A72:EX-TG2"
    change(client, "name", "Fallback name", subject="dmr-group::EX-TG2")
    reply = client.get(
        "/api/v1/search",
        params={"filter": json.dumps({"identities": [{"id": scoped}], "routine": True})},
    )
    assert reply.status_code == 200, reply.text
    [item] = reply.json()["items"]
    assert [(one["id"], one["name"], one["stored"]) for one in item["identities"]] == [
        (scoped, "Fallback name", None)
    ]
    page = ask(client, id=scoped)
    assert (page["identity"]["name"], page["identity"]["stored"]) == ("Fallback name", None)
    # The fallback is only shown: an optimistic write must send the exact scoped value (none).
    refused = change(client, "name", "Scoped name", subject=scoped, was="Fallback name", status=409)
    assert refused["error"]["code"] == "changed_meanwhile"
    change(client, "name", "Scoped name", subject=scoped, was=None)
    page = ask(client, id=scoped)
    assert (page["identity"]["name"], page["identity"]["stored"]) == ("Scoped name", "Scoped name")
    reply = client.get(
        "/api/v1/search",
        params={"filter": json.dumps({"identities": [{"id": scoped}], "routine": True})},
    )
    assert reply.status_code == 200, reply.text
    [item] = reply.json()["items"]
    assert [(one["id"], one["name"], one["stored"]) for one in item["identities"]] == [
        (scoped, "Scoped name", "Scoped name")
    ]
    public = ask(client, id="dmr-group::EX-TG2")
    assert (public["identity"]["name"], public["identity"]["stored"]) == (
        "Fallback name",
        "Fallback name",
    )


def test_scoped_name_override_excludes_fallback_name_matches(world: World) -> None:
    made = data.Recording(
        "ex-scoped-name-override",
        "EX-Receiver-1",
        datetime(2025, 10, 26, 7, tzinfo=UTC),
        data.TRUNKED,
    )
    group = {"talkgroup": "EX-TG3", "source": "EX-Handset", "group": True}
    made.heard(
        "dmr",
        1,
        frequency_hz=data.TRUNKED,
        decoded={"type": "control", **group, "system": 72, "colour": 4},
    )
    made.heard(
        "dmr",
        2,
        frequency_hz=data.TRUNKED + 12_500,
        decoded={"type": "control", **group, "system": 73, "colour": 5},
    )
    load(world, made)
    catch_up(world)
    client = world.browser()
    north = "dmr-group:sys%3A72:EX-TG3"
    south = "dmr-group:sys%3A73:EX-TG3"
    change(client, "name", "Dispatch", subject="dmr-group::EX-TG3")
    change(client, "name", "Maintenance", subject=north)
    catch_up(world)

    def search(query: str) -> set[str]:
        reply = client.get(
            "/api/v1/search",
            params={"q": query, "filter": json.dumps({"routine": True})},
        )
        assert reply.status_code == 200, reply.text
        return {
            one["id"]
            for item in reply.json()["items"]
            for one in item["identities"]
            if one["id"].startswith("dmr-group:")
        }

    assert search("name:Dispatch") == {south}
    assert search("name:Maintenance") == {north}
