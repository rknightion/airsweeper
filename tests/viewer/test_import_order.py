"""Public lists must not depend on which reader the recording writer publishes first."""

from dataclasses import replace
from datetime import datetime

import pytest

from tests.reader_results import Reading, publisher
from tests.viewer.test_alerts import enable, inbox, post
from tests.viewer.test_devices import ask as devices
from tests.viewer.test_edits import World, change, digest, world
from tests.viewer.test_export import Exports, exports
from tests.viewer.test_identities import ask as identity_page
from tests.viewer.test_refresh import catch_up, get
from tests.viewer.test_search import ask
from tests.viewer.test_trunked import ask as trunked

pytest_plugins = ["tests.test_listen_search"]
__all__ = ["exports", "world"]


def _frame(name: str, hour: int, network: str) -> Reading:
    return Reading(
        digest(name),
        "dmr",
        "frame",
        f"2025-01-01T{hour:02}:00:00Z",
        100000,
        {"passed": 1},
        {
            "network": network,
            "parties": [{"scheme": "dmr-radio", "value": "EX-A", "role": "sender"}],
        },
    )


@pytest.mark.parametrize("refreshed", [False, True])
@pytest.mark.parametrize("view", ["identity", "item", "search", "trunked", "first"])
def test_public_event_roles(world: World, refreshed: bool, view: str) -> None:
    """Two network parties may denote the same public identity in a single event."""
    publish = publisher(world.pg, world.folder)
    radio, group = "dmr-radio::EX-A", "dmr-group::EX-A"

    def party(role, network):
        return {
            "scheme": "dmr-group" if role == "group" else "dmr-radio",
            "value": "EX-A",
            "role": role,
            "network": network,
        }

    events = [_frame("paired", 9, "one"), _frame("again", 9, "two"), _frame("self", 10, "two")]
    for event in events[:2]:
        event.fields["parties"] = [
            party(role, net) for net in ("one", "two") for role in ("sender", "group")
        ]
    events[2].fields["parties"] = [party("sender", "one"), party("receiver", "three")]
    publish("example", "first", events)
    assert world.pg.execute("SELECT count(*) FROM radio.event_party").fetchone() == (10,)
    if refreshed:
        catch_up(world)
    client = world.browser()
    span = {"from": "2025-01-01T09:00:00Z", "to": "2025-01-01T11:00:00Z"}
    if view == "identity":
        for params in ({}, {"from": "2025-01-01T08:59:00Z", "to": "2025-01-01T10:01:00Z"}):
            one = identity_page(client, "/one", 200, id=radio, **params)
            assert one["events"] == 3
            assert one["roles"] == {"sender": 3, "receiver": 1}
            assert one["met_count"] == 1
            assert [(p["id"], p["events"]) for p in one["met"]] == [(group, 2)]
            peer = identity_page(client, "/one", 200, id=group, **params)
            assert peer["events"] == 2 and peer["roles"] == {"group": 2}
            assert [(p["id"], p["events"]) for p in peer["met"]] == [(radio, 2)]
    elif view == "item":
        key = events[0].event_key
        listed = identity_page(client, "/item/" + key)["identities"]
        assert [(p["id"], p["roles"]) for p in listed] == [(group, ["group"]), (radio, ["sender"])]
        detail = client.get("/api/v1/items/" + key)
        assert detail.status_code == 200
        assert len(detail.json()["identities"]) == 2
    elif view == "search":
        given = {"identities": [{"id": radio}], "routine": True}
        found = ask(client, filter=given)["items"]
        assert len(found) == 3
        assert [len(row["identities"]) for row in found] == [2, 2, 2]
        assert [len(row["matched"][0]["identities"]) for row in found] == [2, 1, 1]
        [chosen] = ask(client, "/identities", filter=given)["identities"]
        assert {r["role"]: r["events"] for r in chosen["uses"]} == {"sender": 3, "receiver": 1}
    elif view == "trunked":
        for filters, n in (({}, 2), (span, 2), ({"network": "one"}, 1)):
            ranked = trunked(client, "summary", view="pairs", **filters)
            assert [(r["from"]["id"], r["to"]["id"], r["events"]) for r in ranked["rows"]] == [
                (radio, group, n)
            ]
            assert (
                len(trunked(client, "items", sender=radio, recipient=group, **filters)["items"])
                == n
            )
            assert not trunked(client, "items", sender=radio, recipient=radio, **filters)["items"]
        for name, n in (("groups", 2), ("handsets", 3)):
            assert trunked(client, "summary", view=name)["rows"][0]["events"] == n
            assert trunked(client, "summary", view="overview")[name]["rows"][0]["events"] == n
        if refreshed:
            pairs = get(client, "pairs", 200, **span)["pairs"]
            assert [(p["from"]["id"], p["to"]["id"], p["events"]) for p in pairs] == [
                (radio, group, 2)
            ]
    else:
        path = "/api/v1/recordings/first-heard"
        first = client.get(path, params=span).json()["identities"]
        assert sorted(row["id"] for row in first) == [group, radio]
        assert not client.get(path, params={**span, "from": "2025-01-01T10:00:00Z"}).json()[
            "identities"
        ]


def _calls_with_roles(world: World) -> None:
    publish = publisher(world.pg, world.folder)
    rows = []
    for n in range(3):
        row = _frame(f"call-{n}", 9 + n, "one")
        row.fields["parties"] = [{"scheme": "dmr-radio", "role": "sender", "value": "EX-B"}]
        if n < 2:
            row.fields["parties"] += [
                {"scheme": "dmr-radio", "value": "EX-A", "role": role, "network": network}
                for role, network in [("sender", "one"), ("sender", "two"), ("receiver", "two")]
            ]
        rows.append(replace(row, kind="call", columns={"status": "example", "seconds": 1}))
    publish("example", "first", rows)


@pytest.mark.parametrize("view", ["calls", "rank", "index", "evening"])
def test_public_event_projections(world: World, view: str) -> None:
    from airsweeper.viewer.api import unusual
    from airsweeper.viewer.ids import Identity

    _calls_with_roles(world)
    catch_up(world)
    client = world.browser()
    span = {"from": "2025-01-01T09:00:00Z", "to": "2025-01-01T12:00:00Z"}
    if view == "calls":
        choices = client.get("/api/v1/calls/choices").json()["radios"]
        # Scoped choices keep their network so independently saved scoped names display.
        assert [(p["id"], p["calls"]) for p in choices] == [
            ("dmr-radio:one:EX-B", 3),
            ("dmr-radio:one:EX-A", 2),
            ("dmr-radio:two:EX-A", 2),
        ]
    elif view == "rank":
        [winner] = get(client, "identities", 200, limit=1, **span)["identities"]
        assert winner["identity"]["value"] == "EX-B"
    elif view == "index":
        assert world.pg.execute(
            "SELECT cardinality(who) FROM viewer_derived.search_item ORDER BY t"
        ).fetchall() == [(2,), (2,), (1,)]
    else:
        bounds = (datetime.fromisoformat(span["from"]), datetime.fromisoformat(span["to"]))
        evening = world.run(lambda conn: unusual._evening(conn, bounds))
        assert len(evening.groups[Identity("dmr-radio", "EX-A")]) == 2


def test_public_event_export(exports: Exports) -> None:
    _calls_with_roles(exports.world)
    rows = exports.rows("r.path='example'")
    assert {row["key"]: len(row["identities"]) for row in rows} == {
        digest(f"call-{n}"): count for n, count in enumerate((3, 3, 1))
    }


def test_public_event_device(world: World) -> None:
    publish = publisher(world.pg, world.folder)
    event = _frame("device", 9, "one")
    event.fields["parties"] = [
        {"scheme": "sensor", "value": "EX-A", "role": "device", "network": net}
        for net in ("one", "two")
    ]
    publish("example", "first", [replace(event, protocol="sensor")])
    client = world.browser()
    for refreshed in (False, True):
        if refreshed:
            catch_up(world)
        for filters in ({}, {"from": "2025-01-01T00:00:00Z"}):
            page = devices(client, "devices", device="sensor::EX-A", **filters)
            assert page["devices"][0]["receptions"] == len(page["recent"]) == 1


@pytest.mark.parametrize("refreshed", [False, True])
def test_public_pair_rank(world: World, refreshed: bool) -> None:
    publish = publisher(world.pg, world.folder)

    def pair(key, hour, network, sender, recipient, *, target_network=None, kind="frame"):
        event = _frame(key, hour, network)
        event.fields["parties"] = [
            {"scheme": "dmr-radio", "value": sender, "role": "sender"},
            {
                "scheme": "dmr-radio",
                "value": recipient,
                "role": "receiver",
                "network": target_network or network,
            },
        ]
        return replace(
            event,
            kind=kind,
            columns=event.columns | ({"text": "invented"} if kind == "message" else {}),
        )

    # Each public end collides independently. Every private pair is less busy
    # than the 41 competing rows, but their combined pair must rank first.
    frames = [
        pair(f"peer-{i}-{n}", 10, "one", f"EX-{i:02}", "EX-Peer")
        for i in range(41)
        for n in range(2)
    ]
    frames += [
        pair("both-one", 9, "one", "EX-A", "EX-B"),
        pair("sender", 10, "two", "EX-A", "EX-B", target_network="one"),
        pair("recipient", 11, "one", "EX-A", "EX-B", target_network="two"),
    ]
    publish("example", "first", frames)
    publish(
        "second",
        "second",
        [
            pair("both-two", 12, "two", "EX-A", "EX-B"),
            pair("reverse", 13, "two", "EX-B", "EX-A"),
            pair("message", 14, "two", "EX-A", "EX-B", kind="message"),
        ],
    )
    if refreshed:
        catch_up(world)
    client = world.browser()
    a, b = "dmr-radio::EX-A", "dmr-radio::EX-B"
    span = {"from": "2025-01-01T09:00:00Z", "to": "2025-01-01T15:00:00Z"}
    for filters in ({}, span):
        ranked = trunked(client, "summary", view="pairs", **filters)
        assert ranked["total"] == 44
        assert ranked["events"] == 88 and len(ranked["rows"]) == 40
        winner = ranked["rows"][0]
        assert (winner["from"]["id"], winner["to"]["id"], winner["kind"], winner["events"]) == (
            a,
            b,
            "frame",
            4,
        )
        assert (winner["first"][11:13], winner["last"][11:13]) == ("09", "12")
        full = trunked(client, "summary", view="pairs", all="yes", **filters)
        assert full["rows"][:40] == ranked["rows"]
        counts = {(r["from"]["id"], r["to"]["id"], r["kind"]): r["events"] for r in full["rows"]}
        assert len(counts) == len(full["rows"]) == 44
        assert counts[b, a, "frame"] == counts[a, b, "message"] == 1
    directed = {"sender": a, "recipient": b, "kind": "frame"}
    assert trunked(client, "summary", view="pairs", **directed)["rows"] == [winner]
    assert (
        trunked(client, "summary", view="pairs", network="one", **directed)["rows"][0]["events"]
        == 2
    )
    items = trunked(client, "items", view="timeline", **directed)["items"]
    assert [row["t"][11:13] for row in items] == ["12", "11", "10", "09"]
    if refreshed:
        summary = get(client, "pairs", 200, limit=1, **span)
        assert summary["more"]
        [first] = summary["pairs"]
        assert (first["from"]["id"], first["to"]["id"], first["events"]) == (a, b, 5)
        assert len(get(client, "pairs", 200, **span)["pairs"]) == 43


@pytest.mark.parametrize("refreshed", [False, True])
def test_public_identity_choices(
    world: World, refreshed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from airsweeper.viewer.api import identities

    publish = publisher(world.pg, world.folder)
    value = "150012500"
    radio, other = f"dmr-radio::{value}", f"nxdn-radio::{value}"

    def report(i: int, scheme: str) -> Reading:
        row = _frame(f"choice-{i}", 9 + i // 12, f"network-{i}")
        row.fields["parties"][0].update(scheme=scheme, value=value)
        return replace(row, utc=f"2025-01-01T{9 + i // 12:02}:{i % 12:02}:00Z")

    frames = [report(i, "dmr-radio") for i in range(22)] + [report(22, "nxdn-radio")]
    publish("example", "first", reversed(frames))
    if refreshed:
        catch_up(world)
    client = world.browser()
    given = {"identities": [{"value": value}], "routine": True}
    choices = ask(client, "/identities", filter=given)
    assert [row["id"] for row in choices["identities"]] == [radio, other]
    assert not choices["more"]
    assert [row["uses"] for row in choices["identities"]] == [
        [{"role": "sender", "kind": "frame", "events": n}] for n in (22, 1)
    ]
    # The lower edge cuts into one hour. Count the next full hour only once.
    scoped = {
        "identities": [{"id": radio}],
        "from": "2025-01-01T09:05:00Z",
        "to": "2025-01-01T11:00:00Z",
    }
    [one] = ask(client, "/identities", filter=scoped)["identities"]
    assert one["id"] == radio and one["uses"] == [{"role": "sender", "kind": "frame", "events": 17}]
    assert ask(client, q=value)["also_identities"] == [radio, other]
    assert [row["id"] for row in identity_page(client, id=other)["same_number"]] == [radio]
    monkeypatch.setattr(identities, "_MOST", 2)
    listed = identity_page(client, "", value=value)
    assert not listed["more"] and [row["id"] for row in listed["identities"]] == [radio, other]
    # The query must still include every physical party, even on small pages.
    keys = []
    params = {}
    for _ in range(6):
        page = ask(client, filter=given, limit=5, **params)
        keys.extend(row["key"] for row in page["items"])
        if not page["after"]:
            break
        params = {"after": page["after"]}
    assert keys == [row.event_key for row in reversed(frames)]
    publish("example", "second", [report(i, f"other-{i}") for i in range(23, 42)])
    many = ask(client, "/identities", filter=given)
    assert many["more"]
    assert [row["id"] for row in many["identities"]] == [
        radio,
        other,
        *(f"other-{i}::{value}" for i in range(23, 41)),
    ]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_edited_reader_time(world: World, order: tuple[int, int]) -> None:
    publish = publisher(world.pg, world.folder)
    readers = ("first", "second")
    frames = [_frame("kept", 11, "one"), _frame("moved", 12, "two")]
    for index in order:
        publish("example", readers[index], [frames[index]])
    client = world.browser()
    keys = [frame.event_key for frame in frames]
    change(client, "favourite", True, *keys)
    publish("example", readers[1], [replace(frames[1], utc="2025-01-01T09:00:00Z")])
    query = {"has": ["favourite"], "routine": True}
    first = ask(client, filter=query, limit=1)
    assert [item["key"] for item in first["items"]] == keys[:1]
    assert first["after"]
    last = ask(client, filter=query, limit=1, after=first["after"])
    assert [item["key"] for item in last["items"]] == keys[1:]
    assert last["after"] is None
    assert [item["key"] for item in ask(client, filter=query, limit=10)["items"]] == keys


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("when", ["pause", "identity", "group"])
def test_shared_identity_alert(world: World, order: tuple[int, int], when: str) -> None:
    publish = publisher(world.pg, world.folder)
    readers = ("first", "second")
    frames = [_frame("later", 11, "one"), _frame("earlier", 9, "two")]
    scheme = "dmr-radio"
    if when == "group":
        scheme = "dmr-group"
        for frame in frames:
            frame.fields["parties"][0].update(scheme=scheme, role="group")
    client = world.browser()
    rule = {"name": "Example", "when": when, "search": {"q": f"id:{scheme}::EX-A routine:yes"}}
    if when == "pause":
        rule["minutes"] = 30
    follow = enable(client, 0, **rule)
    for index in order:
        publish("example", readers[index], [frames[index]])
    catch_up(world)
    expected = frames[0 if when == "pause" else 1].event_key
    for result in (post(client, "/preview", rule), inbox(client)["Example"]["unread"]):
        assert result["count"] == 1
        assert [item["key"] for item in result["items"]] == [expected]
    if when != "pause":
        assert world.pg.execute(
            "SELECT count(*) FROM viewer.alert_key WHERE follow=%s AND left(ref,4)='who:'",
            (follow,),
        ).fetchone() == (1,)
    else:
        # The other network now has an intervening reception just before the later one.
        recent = replace(_frame("recent", 10, "two"), utc="2025-01-01T10:55:00Z")
        publish("example", readers[1], [frames[1], recent])
        assert [item["key"] for item in post(client, "/preview", rule)["items"]] == [
            recent.event_key
        ]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_dated_device_boundary(world: World, order: tuple[int, int]) -> None:
    publish = publisher(world.pg, world.folder)
    readers = ("first", "second")

    def reading(index: int, hour: int, network: str) -> Reading:
        sensor = {"scheme": "sensor", "value": f"EX-{index:02}", "role": "device"}
        return replace(
            _frame(f"{index}-{network}", hour, network),
            protocol="sensor",
            fields={
                "network": network,
                "parties": [sensor],
                "measurements": [{"name": "level", "value": hour, "unit": "dB"}],
            },
        )

    # The two networks share exactly the public device at the first page boundary.
    batches = [
        [reading(i, 12, "one") for i in range(2, 61)] + [reading(1, 11, "one")],
        [reading(1, 10, "two"), reading(0, 9, "two")],
    ]
    for index in order:
        publish("example", readers[index], batches[index])
    client = world.browser()
    span = {"from": "2025-01-01T00:00:00Z"}

    def both_pages(**filters: str) -> list:
        first = devices(client, "devices", **filters)
        assert first["after"] == "sensor::EX-01"
        last = devices(client, "devices", after=first["after"], **filters)
        assert last["after"] is None
        rows = first["devices"] + last["devices"]
        assert [row["device"]["id"] for row in rows] == [
            f"sensor::EX-{i:02}" for i in range(60, -1, -1)
        ]
        return rows

    expected = both_pages()
    assert both_pages(**span) == expected
    shared = expected[-2]
    assert shared["receptions"] == shared["readings"] == 2
    assert shared["last_measured"]["value"] == 11
    catch_up(world)
    assert both_pages(**span, unit="dB") == expected
    detail = devices(client, "devices", device="sensor::EX-01", **span)
    assert detail["devices"] == [shared]
    assert [item["value"] for item in detail["recent"]] == [11, 10]
