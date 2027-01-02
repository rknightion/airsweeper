"""The trunked viewer against the real search copy, with only invented rows."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from psycopg import AsyncCursor
from psycopg.errors import QueryCanceled
from psycopg_pool import AsyncConnectionPool
from starlette.testclient import TestClient

from airsweeper.viewer import create_app, paging, refresh
from airsweeper.viewer.refresh import trunked as hours
from tests.viewer import data
from tests.viewer.data import trunked
from tests.viewer.test_app import settings
from tests.viewer.test_devices import ask as devices
from tests.viewer.test_edits import World, change, world
from tests.viewer.test_refresh import catch_up, load, remove

pytest_plugins = ["tests.test_listen_search"]
__all__ = ["world"]
DATES = {"from": trunked.START.isoformat(), "to": trunked.END.isoformat()}
GROUP = {**DATES, "group": trunked.GROUP}


def ask(client: TestClient, path: str, **params: Any) -> dict[str, Any]:
    reply = client.get(f"/api/v1/trunked/{path}", params=params)
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_talkgroup_timeline_and_affiliation_share_snapshot(world: World) -> None:
    made = trunked.recording("ex-incident")
    made.heard("dmr", 1, decoded={
        **trunked.GROUP_FIELDS, "type": "channel grant", "channel": 7, "grant_slot": 2,
    })  # fmt: skip
    made.add("calls", "dmr", 2, slot=2, seconds=4, status="audio", file="ex-call.mp3",
             **trunked.GROUP_FIELDS)  # fmt: skip
    load(world, made)
    client = world.browser()
    scope = {"talkgroup": trunked.GROUP, "view": "timeline"}
    page = ask(client, "items", **scope)
    call, grant = page["items"]
    assert (call["seconds"], call["audio"], call["snippet"]) == (4, "stored", None)
    assert (grant["grant_channel"], grant["grant_slot"]) == (7, 2)
    assert grant["possible_call"] == {"key": call["key"], "freq_hz": call["freq_hz"]}
    late = trunked.recording("ex-later")
    late.heard("dmr", 6, decoded={**trunked.GROUP_FIELDS, "type": "channel grant"})
    load(world, late)
    assert ask(client, "items", **scope, marker=page["marker"], activity="grant")["items"] == [
        grant
    ]
    [row] = ask(client, "summary", view="affiliations", marker=page["marker"])["rows"]
    assert (row["unit"]["id"], row["talkgroup"]["id"], row["last"]) == (
        trunked.RADIO,
        trunked.GROUP,
        call["t"],
    )


def test_grant_does_not_guess_between_calls_or_slots(world: World) -> None:
    made = trunked.recording("ex-ambiguous")
    for slot in (1, 2):
        made.heard("dmr", slot, decoded={
            **trunked.GROUP_FIELDS, "type": "channel grant", "grant_slot": slot,
        })  # fmt: skip
    for at in (2, 3):
        made.add("calls", "dmr", at, slot=1, seconds=1, status="failed", **trunked.GROUP_FIELDS)
    load(world, made)
    grants = ask(world.browser(), "items", activity="grant")["items"]
    assert [(g["grant_slot"], g["possible_call"]) for g in grants] == [(2, None), (1, None)]


def _pages_and_arrivals(world: World, client: TestClient) -> None:
    group = """FROM radio.event e JOIN radio.recording r ON r.id=e.recording_id
        JOIN radio.event_party x ON x.event_id=e.id JOIN radio.party p ON p.id=x.party_id
        WHERE p.scheme='dmr-group' AND p.value='EX-Group' AND x.role='group'
        AND e.kind='frame' AND e.t>=%s AND e.t<%s"""
    where = (trunked.START, trunked.END)
    wanted = world.pg.execute(
        f"SELECT e.event_key,r.uid {group} ORDER BY e.t DESC,e.uid DESC,r.uid DESC".encode(), where
    ).fetchall()
    breakdown = dict(
        world.pg.execute(f"SELECT e.frame_type,count(*) {group} GROUP BY 1".encode(), where)
    )
    assert len(wanted) == sum(breakdown.values()) == 133
    got = ask(client, "items", **GROUP, limit=13)
    marker = got["marker"]
    summary = ask(client, "summary", view="frames", **GROUP, marker=marker)
    assert summary["count_state"] == "exact" and summary["events"] == 133
    assert {a["label"]: a["events"] for a in summary["breakdown"]} == breakdown

    late = trunked.recording("ex-late-trunked")
    for at in (7, 350):  # one before the page boundary and one after it
        late.heard("dmr", at, decoded={"type": "late control", **trunked.GROUP_FIELDS})
    late.heard("dmr", 9, decoded={"type": "late control", "source": "EX-Unrelated"})
    trunked.install(world.pg, world.folder, late, replica=True)
    assert ask(client, "arrivals", **GROUP, marker=marker) == {"count": 2, "state": "exact"}
    assert ask(client, "summary", view="frames", **GROUP, marker=marker)["events"] == 133

    seen = [(row["key"], row["recording"]) for row in got["items"]]
    while got["after"]:
        got = ask(client, "items", **GROUP, after=got["after"], limit=13)
        assert got["marker"] == marker and got["arrivals"]["count"] == 2
        seen.extend((row["key"], row["recording"]) for row in got["items"])
        assert len(seen) <= 133
    assert seen == [(key, rec.hex) for key, rec in wanted]
    assert len({key for key, _ in seen}) == 133
    partial = ask(client, "summary", view="frames", **GROUP)
    assert partial["events"] == 133 and partial["pending"] == 1
    assert partial["count_state"] == "at least"
    catch_up(world)
    assert ask(client, "summary", view="frames", **GROUP)["events"] == 135

    # A repeated public key and timestamp are allowed on different recordings. The third
    # element of the cursor must keep the second recording reachable with a one-item page.
    world.pg.execute("""WITH twin AS (SELECT e.* FROM radio.event e WHERE e.event_key=%s)
        INSERT INTO radio.event(t,freq_hz,uid,event_key_bytes,recording_id,protocol_id,decoder_id,kind,checked,frame_type,fields)
        SELECT t,freq_hz,twin.uid,event_key_bytes,(SELECT max(id) FROM radio.recording),
            protocol_id,decoder_id,kind,checked,'twin test',fields FROM twin""", (seen[0][0],))  # fmt: skip
    world.pg.execute(
        "UPDATE radio.event SET frame_type='twin test' WHERE event_key=%s", (seen[0][0],)
    )
    got = ask(client, "items", **DATES, frame="twin test", limit=1)
    following = ask(client, "items", **DATES, frame="twin test", limit=1, after=got["after"])
    first, second = got["items"][0], following["items"][0]
    assert first["key"] == second["key"] == seen[0][0]
    assert first["t"] == second["t"] and first["recording"] > second["recording"]
    assert following["after"] is None


def _scope_and_timelines(world: World, client: TestClient) -> None:
    channels = ask(client, "summary", view="channels", **DATES)
    assert channels["total"] == 71 and len(channels["rows"]) == 40
    expanded = ask(client, "summary", view="channels", all="yes", **DATES)
    assert len({(r["freq_hz"], r["system"]) for r in expanded["rows"]}) == 71
    overview = ask(client, "summary", view="overview", **DATES)
    assert overview["systems"] == 4 and overview["channels"]["total"] == 71
    assert ask(client, "summary", view="frames", group=trunked.GROUP)["events"] == 134

    cut = trunked.START + timedelta(seconds=65)
    chosen = {**DATES, "from": cut.isoformat(), "radio": trunked.RADIO, "slot": "2"}
    [expected] = world.pg.execute(
        """SELECT count(*) FROM radio.event e
        WHERE e.kind='frame' AND e.t>=%s AND e.t<%s AND e.fields#>>'{decoded,slot}'='2'
        AND e.fields#>>'{decoded,source}'='EX-Handset'""",
        (cut, trunked.END),
    ).fetchone()
    found = ask(client, "summary", view="frames", **chosen)
    assert found["events"] == expected == 51
    assert sum(r["events"] for r in found["breakdown"]) == expected
    [channel] = ask(client, "summary", view="channels", **chosen)["rows"]
    assert (channel["frames"], channel["calls"], channel["events"]) == (expected, 1, expected + 1)
    assert ask(client, "summary", view="groups", **chosen)["rows"][0]["frames"] == expected
    assert ask(client, "summary", view="handsets", **chosen)["rows"][0]["frames"] == expected
    assert ask(client, "summary", view="overview", **chosen)["frames"] == expected
    pairs = ask(client, "summary", view="pairs", **chosen)
    assert sum(r["events"] for r in pairs["rows"] if r["kind"] == "frame") == expected

    for system, extra, n in (
        ("DMR", {"network": 72, "site": 6, "opcode": 3, "service": "test service", "colour": 4, "protection": "false"}, 133),
        ("NXDN", {"network": 19}, 1), ("TETRA", {"network": "1:2", "site": 3, "colour": 7}, 1),
        ("MPT 1327", {"network": 27}, 1),
    ):  # fmt: skip
        assert ask(client, "summary", view="frames", **DATES, system=system, **extra)["events"] == n
        assert (
            ask(
                client,
                "summary",
                view="frames",
                **DATES,
                system=system,
                **(extra | {"network": 9999}),
            )["events"]
            == 0
        )
    for field in ("site", "opcode", "service", "colour", "protection"):
        assert (
            ask(client, "summary", view="frames", **GROUP, **{field: "not a match"})["events"] == 0
        )

    timeline = ask(client, "items", view="timeline", **GROUP)
    assert any(row["encrypted"] and row["activity"] == "call" for row in timeline["items"])
    assert {"call", "grant", "registration", "control"} <= {
        row["activity"] for row in timeline["items"]
    }
    assert trunked.HIDDEN not in str(timeline)
    assert all(
        {"key", "recording"} <= row.keys() and not ({"raw", "text", "fields", "id"} & row.keys())
        for row in timeline["items"]
    )
    assert ask(client, "summary", view="timeline", **GROUP, protection="true")["events"] == 1
    handset = ask(client, "summary", view="timeline", **DATES, radio=trunked.RADIO)
    assert {r["label"]: r["events"] for r in handset["breakdown"]} == {
        "grant": 45,
        "registration": 44,
        "control": 44,
        "text": 3,
        "call": 2,
        "status": 1,
        "position": 1,
    }

    named = ask(client, "summary", view="pairs", kind="message", **DATES)
    assert Counter((r["from"]["id"], r["to"]["id"]) for r in named["rows"]) == {
        (trunked.RADIO, trunked.PEER): 1,
        (trunked.PEER, trunked.RADIO): 1,
    }
    for r in named["rows"]:
        assert r["events"] == 1 and r["kind"] == "message" and r["first"] == r["last"]
        assert ask(client, "summary", view="timeline", kind="message", **DATES,
            sender=r["from"]["id"], recipient=r["to"]["id"])["events"] == 1  # fmt: skip


def test_trunked_scope_and_frozen_pages(world: World) -> None:
    trunked.fill(world.pg, world.folder, replica=True)
    client = world.browser()
    _scope_and_timelines(world, client)
    catch_up(world)
    _scope_and_timelines(world, client)
    _pages_and_arrivals(world, client)
    bad = client.get("/api/v1/trunked/summary", params={"raw": "something"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "bad_filter"


def test_trunked_rank_sort_before_top_cut(world: World) -> None:
    trunked.fill(world.pg, world.folder, replica=True)
    client = world.browser()
    scope = {"view": "channels", **DATES}
    default = ask(client, "summary", **scope)
    full = ask(client, "summary", **scope, all="yes")["rows"]
    expected = sorted(full, key=lambda row: (-row["freq_hz"], row["system"]))[:40]
    for refreshed in (False, True):
        if refreshed:
            catch_up(world)
        reply = client.get("/api/v1/trunked/summary", params={**scope, "sort": "-freq"})
        assert reply.status_code == 200, "frequency sort is not available on trunked ranks"
        ranked = reply.json()
        assert ranked["rows"] == expected != default["rows"]
        assert ranked["marker"] == default["marker"]
        assert ranked["after"] is None and ranked["total"] == 71
        assert (
            ask(client, "summary", **scope, sort="-freq", marker=ranked["marker"])["rows"]
            == expected
        )


def test_trunked_rank_voice_counts_and_primary_channel(world: World) -> None:
    made = trunked.recording("ex-rank-voice")
    for i in range(4):
        made.heard("dmr", i + 1, decoded={"type": "control", **trunked.GROUP_FIELDS})
    for i, (name, encrypted, hz) in enumerate((
        ("EX-Clear", False, data.TRUNKED + 1), ("EX-Clear", False, data.TRUNKED + 1),
        ("EX-Clear", False, data.TRUNKED), ("EX-Private", True, data.TRUNKED),
        ("EX-Private", True, data.TRUNKED), ("EX-Private", True, data.TRUNKED),
        ("EX-Private", True, data.TRUNKED),
    )):  # fmt: skip
        made.add("calls", "dmr", i + 10, frequency_hz=hz, seconds=1,
                 encrypted="yes" if encrypted else None, status="encrypted" if encrypted else "ok",
                 talkgroup=name, source=trunked.GROUP_FIELDS["source"], group=True)  # fmt: skip
    trunked.install(world.pg, world.folder, made, replica=True)
    client = world.browser()
    for refreshed in (False, True):
        if refreshed:
            catch_up(world)
        for span in ({}, DATES):
            groups = ask(client, "summary", view="groups", sort="-clear_calls", **span)["rows"]
            assert [row["who"]["value"] for row in groups] == ["EX-Clear", "EX-Group", "EX-Private"]
            assert (groups[0]["freq_hz"], groups[0]["system"], groups[0]["clear_calls"]) == (
                data.TRUNKED + 1,
                "DMR",
                3,
            )
            assert (
                ask(client, "summary", view="groups", sort="-calls", **span)["rows"][0]["who"][
                    "value"
                ]
                == "EX-Private"
            )
            channel = ask(client, "summary", view="channels", sort="-clear_calls", **span)["rows"][
                0
            ]
            assert (channel["freq_hz"], channel["clear_calls"]) == (data.TRUNKED + 1, 2)
            pairs = ask(client, "summary", view="pairs", kind="call", sort="last", **span)["rows"]
            assert [(row["to"]["value"], row["kind"], row["events"]) for row in pairs] == [
                ("EX-Clear", "call", 3),
                ("EX-Private", "call", 4),
            ]


def test_overview_scans_each_projection_once(world: World) -> None:
    """Count actual table reads in the plans for one complete HTTP response."""
    trunked.fill(world.pg, world.folder, replica=True)
    catch_up(world)
    client = world.browser()
    execute = AsyncCursor.execute
    scans: Counter[str] = Counter()

    def inspect(node: dict[str, Any]) -> None:
        if table := node.get("Relation Name"):
            scans[table] += 1
        for child in node.get("Plans", []):
            inspect(child)

    async def explain(cursor: AsyncCursor, query: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(query, bytes) and b"viewer_derived.trunked_" in query:
            async with cursor.connection.cursor() as probe:
                await execute(probe, b"EXPLAIN (ANALYSE, FORMAT JSON) " + query, *args, **kwargs)
                [[plan]] = await probe.fetchall()
                inspect(plan[0]["Plan"])
        return await execute(cursor, query, *args, **kwargs)

    for filters in ({}, DATES):
        scans.clear()
        with patch.object(AsyncCursor, "execute", explain):
            overview = ask(client, "summary", **filters)
        for view in ("channels", "groups", "handsets"):
            full = ask(client, "summary", view=view, **filters)
            assert overview[view] == {"rows": full["rows"][:7], "total": full["total"]}
            assert overview["events"] == full["events"]
        if filters:
            # One check for competing tunings, then one pass over the matching hours.
            assert scans["trunked_hour"] == 2
        else:
            # The whole-archive projections now share one physical table.
            assert scans["trunked_total"] == 1
            assert not scans["trunked_channel"] and not scans["trunked_party"]


def test_frames_count_progress_under_load(world: World) -> None:
    """Simulate a busy database cancelling large reads after a continuation."""
    trunked.fill(world.pg, world.folder, replica=True)
    client = world.browser()
    query = {**DATES, "view": "frames", "protection": "false"}
    first = ask(client, "items", limit=1, **query)
    assert first["after"]
    expected = ask(client, "summary", **query)
    execute = AsyncCursor.execute

    async def busy(cursor: AsyncCursor, sql: Any, params: Any = None, **kwargs: Any) -> Any:
        if isinstance(params, dict) and params.get("_want", 0) > 5000:
            raise QueryCanceled
        return await execute(cursor, sql, params, **kwargs)

    with patch.object(AsyncCursor, "execute", busy):
        rest = ask(client, "summary", after=first["after"], **query)
    assert rest["marker"] == first["marker"]
    assert rest["count_state"] == "exact" and rest["events"] == expected["events"] - 1


def test_frames_statement_timeout(tmp_path: Path) -> None:
    """A cancellation outside the bounded walk must still identify the failed section."""
    with (
        TestClient(create_app(settings(tmp_path)), "http://localhost") as client,
        patch.object(AsyncConnectionPool, "connection", side_effect=QueryCanceled),
    ):
        for route, section in (("items", "list"), ("summary", "count")):
            reply = client.get(f"/api/v1/trunked/{route}?view=frames")
            assert reply.status_code == 504
            error = reply.json()["error"]
            assert error["retry"] and f"Frames {section}" in error["message"], error


def test_frames_timeout_continuation(world: World) -> None:
    trunked.fill(world.pg, world.folder, replica=True)
    client = world.browser()
    query = {**DATES, "view": "frames"}
    expected = ask(client, "items", **query, limit=80)
    first = ask(client, "items", **query)
    assert first["after"]
    following = {**query, "after": first["after"]}
    # Block just the matching step, not the time bounds or the connection check.
    with world.pg.transaction():
        world.pg.execute("LOCK TABLE radio.protocol IN ACCESS EXCLUSIVE MODE")
        reply = client.get("/api/v1/trunked/items", params=following)
    assert reply.status_code == 503, reply.text
    error = reply.json()["error"]
    assert error["retry"] and "Frames" in error["message"], error
    second = ask(client, "items", **following)
    assert second["marker"] == first["marker"]
    assert first["items"] + second["items"] == expected["items"]
    assert second["after"] == expected["after"]


def test_whole_archive_rankings_survive_replacement_and_removal(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    trunked.fill(world.pg, world.folder, replica=True)
    client = world.browser()
    views = ("overview", "channels", "groups", "handsets", "pairs", "frames", "timeline")

    def answers() -> dict[str, dict]:
        result = {}
        for view in views:
            page = ask(client, "summary", view=view)
            assert page["count_state"] == "exact" and page["after"] is None
            result[view] = {
                k: v for k, v in page.items() if k not in ("as_of", "marker", "pending")
            }
        return result

    # The small archive fits in one page of original events. Its full replies,
    # including ties, names and time bounds, must survive the change of source.
    original = answers()
    # A network filter can distinguish source parties. The public pair key
    # without that filter is scheme, value and kind, just as after refresh.
    pairs = original["pairs"]["rows"]
    assert [
        row["events"]
        for row in pairs
        if row["kind"] == "frame"
        and row["from"]["id"] == trunked.RADIO
        and row["to"]["id"] == trunked.GROUP
    ] == [134]
    # Avoid accidental equality with the source's disposable party numbers.
    world.pg.execute("ALTER TABLE viewer_derived.identity ALTER COLUMN id RESTART WITH 1000000")
    catch_up(world)
    assert world.pg.execute(
        "SELECT min(party_id)>=1000000 FROM viewer_derived.trunked_party"
    ).fetchone() == (True,)
    world.pg.execute("REVOKE SELECT ON viewer_derived.trunked_hour FROM example_read")
    assert answers() == original
    first = trunked.recording("extra")
    for offset in (0, 700):
        first.heard("dmr", 1, frequency_hz=data.TRUNKED + offset,
                    decoded={"type": "control", "frame_hex": "abcd", **trunked.GROUP_FIELDS})  # fmt: skip
    load(world, first)
    catch_up(world)
    added = ask(client, "summary")
    frames = original["overview"]["frames"]
    assert added["frames"] == frames + 1
    assert (
        added["groups"]["rows"][0]["frames"]
        == original["overview"]["groups"]["rows"][0]["frames"] + 1
    )

    other = trunked.recording("extra")
    for second in (1, 2):
        other.heard("dmr", second, decoded={"type": "control"})
    load(world, other, "2")
    pending = ask(client, "summary")
    assert pending["count_state"] == "at least" and pending["pending"] == 1
    assert pending["frames"] == frames and pending["groups"] == original["overview"]["groups"]
    # A deferred hourly refresh must not let the next step stamp old rows as current.
    with monkeypatch.context() as waiting:
        waiting.delitem(refresh._STEPS, "trunked")
        catch_up(world)
    waiting_for_hours = ask(client, "summary")
    assert waiting_for_hours["pending"] == 1 and waiting_for_hours["frames"] == frames
    world.pg.execute("UPDATE viewer_derived.loaded SET retry=now() WHERE step='trunked-totals-v2'")
    catch_up(world)
    assert ask(client, "summary")["frames"] == frames + 2
    remove(world, "extra")
    assert ask(client, "summary")["frames"] == frames
    catch_up(world)
    assert answers() == original


def test_trunked_group_partition_reads(world: World) -> None:
    """A busy group's links should not probe a different month for every event."""
    old = trunked.recording("ex-december", trunked.START - timedelta(days=9))
    old.heard("dmr", 0, decoded={"type": "other"})
    trunked.install(world.pg, world.folder, old, replica=True)
    current = trunked.recording("ex-january")
    for i in range(300):
        current.heard("dmr", i / 100, decoded={"type": "busy", **trunked.GROUP_FIELDS})
    trunked.install(world.pg, world.folder, current, replica=True)
    world.pg.execute("ANALYSE")
    client = world.browser()
    execute = AsyncCursor.execute
    scans: Counter[str] = Counter()

    async def explain(cursor: AsyncCursor, query: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(query, bytes) and b"event_party" in query:
            async with cursor.connection.cursor() as probe:
                await execute(
                    probe, b"EXPLAIN (ANALYSE, TIMING OFF, FORMAT JSON) " + query, *args, **kwargs
                )
                [[plan]] = await probe.fetchall()
                nodes = [plan[0]["Plan"]]
                for node in nodes:
                    nodes.extend(node.get("Plans", []))
                    if table := node.get("Relation Name"):
                        scans[table] += node["Actual Loops"]
        return await execute(cursor, query, *args, **kwargs)

    with patch.object(AsyncCursor, "execute", explain):
        page = ask(client, "summary", view="frames", group=trunked.GROUP)
    assert page["events"] == 300
    assert scans["frame_202501"]
    assert scans["frame_202412"] < 10, "unrelated frame partition probed for each group event"


def test_links_caps_final_step_to_remaining_want(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a high-yield step, Links should not fetch 5,000 rows for a small remainder."""
    from airsweeper.viewer.api import trunked as trunked_api
    from airsweeper.viewer.query import walk

    monkeypatch.setattr(trunked_api, "Clock", lambda _: walk.Clock(30.0))
    made = trunked.recording("ex-links-cap")
    made.heard("dmr", 0, decoded={"type": "busy", "slot": 1, **trunked.GROUP_FIELDS})
    trunked.install(world.pg, world.folder, made, replica=True)
    world.pg.execute("""WITH original AS (SELECT * FROM radio.event), copies AS (
        INSERT INTO radio.event(t,freq_hz,uid,event_key_bytes,recording_id,protocol_id,decoder_id,
            kind,checked,frame_type,fields)
        SELECT t+n*interval '1 millisecond',freq_hz,left(k,32)::uuid,decode(k,'hex'),recording_id,
            protocol_id,decoder_id,kind,checked,'busy',fields FROM original,
            (SELECT n,encode(sha256(int8send(n)),'hex') k FROM generate_series(1,10800) n) numbers
        RETURNING id,t)
        INSERT INTO radio.event_party SELECT c.id,x.party_id,x.role,c.t
        FROM copies c CROSS JOIN radio.event_party x""")
    world.pg.execute("ANALYSE")
    client = world.browser()
    execute = AsyncCursor.execute
    sizes: list[int] = []

    async def record(
        cursor: AsyncCursor, query: Any, params: Any = None, *args: Any, **kwargs: Any
    ) -> Any:
        if isinstance(params, dict) and "_parties" in params and "_size" in params:
            sizes.append(params["_size"])
            if len(sizes) == 3:
                # Simulate a busy runner without changing the SQL or cancelling the read.
                await asyncio.sleep(0.3)
        return await execute(cursor, query, params, *args, **kwargs)

    # Feed batch sizing a fast elapsed time, but keep its arithmetic and the real deadline.
    next_size = walk._next
    monkeypatch.setattr(walk, "_next", lambda size, share, _took: next_size(size, share, 0.01))
    with patch.object(AsyncCursor, "execute", record):
        page = ask(client, "summary", view="frames", **GROUP, slot=1)
    assert page["events"] == 10_000
    assert sizes[:-1] == [200, 800, 3200, 5000], f"Links did not reach the full batch: {sizes}"
    assert sizes[-1] < 1500, f"final Links step over-fetched: {sizes}"


def test_trunked_busy_history(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before the first refresh, each section is bounded and repeatable."""
    # This tests the 10,000-row section cap and cursors, not the 0.65 s wall-clock
    # deadline. test_frames_count_progress_under_load checks the deadline path.
    from airsweeper.viewer.api import trunked as trunked_api
    from airsweeper.viewer.query.walk import Clock

    monkeypatch.setattr(trunked_api, "Clock", lambda _: Clock(30.0))
    made = trunked.recording("ex-busy")
    made.heard("dmr", 0, decoded={"type": "early", "slot": 1, **trunked.GROUP_FIELDS})
    trunked.install(world.pg, world.folder, made, replica=True)
    world.pg.execute("""WITH original AS (SELECT * FROM radio.event), copies AS (
        INSERT INTO radio.event(t,freq_hz,uid,event_key_bytes,recording_id,protocol_id,decoder_id,
            kind,checked,frame_type,fields)
        SELECT t+(n/3)*interval '1 millisecond',freq_hz,left(k,32)::uuid,decode(k,'hex'),recording_id,
            protocol_id,decoder_id,kind,checked,'busy',fields FROM original,
            (SELECT n,encode(sha256(int8send(n)),'hex') k FROM generate_series(1,20004) n) numbers
        RETURNING id,t)
        INSERT INTO radio.event_party SELECT c.id,x.party_id,x.role,c.t
        FROM copies c CROSS JOIN radio.event_party x""")
    # Include the physical frame partitions when event is the compatibility view.
    world.pg.execute("ANALYSE")
    client = world.browser()
    first = ask(client, "summary", view="overview")
    assert first["events"] == 10_000, "overview must not rank the whole history"
    assert first["count_state"] == "at least" and first["after"]
    assert first["frames"] == 10_000
    for view in ("channels", "groups", "handsets", "pairs"):
        part = ask(client, "summary", view=view)
        assert part["after"] == first["after"]
        assert part["rows"][0]["events"] == 10_000
    # There are three keys at almost every timestamp. Carry both exact boundaries of the
    # second section into a filtered list, including the last key of the section.
    middle = ask(client, "summary", view="groups", after=first["after"])
    sorted_middle = ask(client, "summary", view="groups", sort="-calls", after=first["after"])
    assert sorted_middle["marker"] == middle["marker"] == first["marker"]
    assert sorted_middle["after"] == middle["after"]
    assert sorted_middle["rows"][0]["events"] == middle["rows"][0]["events"] == 10_000
    span = {"marker": first["marker"], "before": first["after"], "through": middle["after"]}
    assert ask(client, "summary", view="frames", **GROUP, **span)["events"] == 10_000
    first_keys = world.pg.execute(
        "SELECT event_key FROM radio.event ORDER BY t DESC,uid DESC LIMIT 3 OFFSET 10000"
    ).fetchall()
    section = ask(client, "items", **span, limit=2)
    assert [one["key"] for one in section["items"]] == [row[0] for row in first_keys[:2]]
    rest = ask(client, "items", **span, limit=1, after=section["after"])
    assert rest["items"][0]["key"] == first_keys[2][0]
    tail = ask(client, "summary", view="frames", **GROUP, slot=1)
    assert tail["breakdown"] == [{"label": "busy", "events": 10_000}]
    late = trunked.recording("ex-new-busy")
    late.heard("dmr", 0, decoded={"type": "arrival", "slot": 1, **trunked.GROUP_FIELDS})
    trunked.install(world.pg, world.folder, late, replica=True)
    for expected in (10_000, 5):
        tail = ask(client, "summary", view="frames", **GROUP, slot=1, after=tail["after"])
        assert tail["events"] == expected
    assert not tail["after"] and tail["marker"] == first["marker"]
    assert {r["label"]: r["events"] for r in tail["breakdown"]} == {"busy": 4, "early": 1}
    assert ask(client, "summary", view="timeline", radio=trunked.RADIO)["events"] == 10_000
    fresh = ask(client, "summary", view="frames", frame="early")
    assert fresh["events"] == 1 and fresh["count_state"] == "exact"
    mixed = client.get(
        "/api/v1/trunked/summary", params={"after": first["after"], "marker": fresh["marker"]}
    )
    assert mixed.status_code == 400 and mixed.json()["error"]["code"] == "bad_filter"
    assert client.get("/api/v1/trunked/summary?after=expired").status_code == 410


def test_whole_period_changes_the_leader(world: World) -> None:
    made = trunked.recording("ex-leaders")
    for i, name in enumerate(("Older", "Newer")):
        made.heard("dmr", i * 3600, channel=i, decoded={
            "type": "control", "talkgroup": f"EX-{name}", "source": f"EX-{i}", "group": True,
        })  # fmt: skip
    trunked.install(world.pg, world.folder, made, replica=True)
    world.pg.execute("""WITH copies AS (
        INSERT INTO radio.event(t,freq_hz,uid,event_key_bytes,recording_id,protocol_id,decoder_id,
            kind,checked,frame_type)
        SELECT t+n*interval '1 millisecond',freq_hz,left(k,32)::uuid,decode(k,'hex'),recording_id,
            protocol_id,decoder_id,kind,checked,frame_type FROM radio.event,
            LATERAL (SELECT n,encode(sha256(int8send(n+freq_hz)),'hex') k
                FROM generate_series(1,CASE WHEN freq_hz=%s THEN 12000 ELSE 10000 END) n) a
        RETURNING id,t,freq_hz)
        INSERT INTO radio.event_party SELECT c.id,x.party_id,x.role,c.t FROM copies c
        JOIN radio.event e USING(freq_hz) JOIN radio.event_party x ON x.event_id=e.id""", (data.TRUNKED,))  # fmt: skip
    world.pg.execute("ANALYSE radio.event; ANALYSE radio.event_party")
    catch_up(world)
    client = world.browser()
    archive = ask(client, "summary")
    assert archive["after"] is None and archive["count_state"] == "exact"
    assert archive["frames"] == 22_002
    assert archive["groups"]["rows"][0]["who"]["value"] == "EX-Older"
    span = {"from": "2025-01-05T00:00:01Z", "to": "2025-01-05T01:00:10Z"}
    expected = world.pg.execute(
        """SELECT freq_hz,count(*),min(t),max(t) FROM radio.event WHERE t>=%s AND t<%s
        GROUP BY 1 ORDER BY 2 DESC""",
        tuple(span.values()),
    ).fetchall()
    assert [n for _, n, *_ in expected] == [11001, 10000]
    # Ranking a closed hour or either partial hour must not re-read individual links.
    world.pg.execute("REVOKE SELECT ON radio.event_party FROM example_read")
    result = ask(client, "summary", system="DMR", **span)
    assert result["events"] == result["frames"] == 21001
    assert result["after"] is None and result["count_state"] == "exact"
    assert [(r["freq_hz"], r["events"]) for r in result["channels"]["rows"]] == [
        (freq, n) for freq, n, *_ in expected
    ]
    for part, winner in (("groups", "EX-Older"), ("handsets", "EX-0")):
        first, second = result[part]["rows"]
        assert (first["who"]["value"], first["frames"], second["frames"]) == (winner, 11001, 10000)
        assert first["first"] == "2025-01-05T00:00:01.000000Z"
        assert first["last"] == "2025-01-05T00:00:12.000000Z"
    counts = ask(client, "summary", view="frames", freq=data.TRUNKED, **span)
    assert counts["breakdown"] == [{"label": "control", "events": 11001}]
    assert ask(client, "summary", view="timeline", group="dmr-group::EX-Older")["events"] == 12001
    latest = ask(client, "summary", view="groups", **{"from": "2025-01-05T01:00:00Z"})
    assert latest["rows"][0]["who"]["value"] == "EX-Newer"


def test_frame_tunings_across_pages_and_refresh(world: World) -> None:
    made = trunked.recording("ex-tunings")
    for hz, second, body in (
        (0, 1, "abcd"),
        (810, 1.00002, "abcd"),
        (900, 1, "abcd"),
        (900, 1, "fade"),
        (12500, 1, "abcd"),
        (0, 2, "abcd"),
    ):
        made.heard(
            "dmr",
            second,
            frequency_hz=data.TRUNKED + hz,
            decoded={"type": "control", "frame_hex": body, **trunked.GROUP_FIELDS},
        )
    trunked.install(world.pg, world.folder, made, replica=True)
    client = world.browser()
    for refreshed in (False, True):
        if refreshed:
            catch_up(world)
            assert world.pg.execute("""SELECT freq_hz,sum(n) FROM viewer_derived.trunked_hour
                GROUP BY 1 ORDER BY 1""").fetchall() == [
                (data.TRUNKED, 2), (data.TRUNKED + 900, 1), (data.TRUNKED + 12500, 1),
            ]  # fmt: skip
        got = ask(client, "summary")
        assert got["frames"] == got["groups"]["rows"][0]["events"] == 4
        assert ask(client, "summary", view="frames", **GROUP)["events"] == 4
        page = ask(client, "items", limit=2)
        rest = ask(client, "items", limit=2, after=page["after"])
        assert not rest["after"]
        assert sorted(r["freq_hz"] - data.TRUNKED for r in page["items"] + rest["items"]) == [
            0,
            0,
            900,
            12500,
        ]


def test_copies_are_found_by_time_in_a_large_recording(world: World) -> None:
    """Reading the whole recording's index again for every frame would take minutes."""
    made = trunked.recording("ex-many-frames")
    made.heard("dmr", 0, decoded={"type": "control", "frame_hex": "abcd"})
    trunked.install(world.pg, world.folder, made, replica=True)
    world.pg.execute("""INSERT INTO radio.event(t,freq_hz,uid,event_key_bytes,recording_id,protocol_id,
            decoder_id,kind,checked,frame_type,fields)
        SELECT t+(n/2)*interval '30 milliseconds',freq_hz+n%2*900,left(k,32)::uuid,decode(k,'hex'),recording_id,
            protocol_id,decoder_id,kind,checked,frame_type,fields FROM radio.event,
            (SELECT n,encode(sha256(int8send(n)),'hex') k FROM generate_series(2,20001) n) numbers""")
    world.pg.execute("ANALYSE")
    world.pg.execute("SET search_path=radio")
    query = f"FROM event e WHERE {hours.one('true')}"
    [[found]] = world.pg.execute(f"EXPLAIN (FORMAT JSON) SELECT e.id {query}".encode())
    used, waiting = set(), [found[0]["Plan"]]
    while waiting:
        node = waiting.pop()
        waiting.extend(node.get("Plans", ()))
        used.add(node.get("Index Name"))
    # Accept only time lookups, including a partition's equivalent (protocol_id,t).
    timed = world.pg.execute("""SELECT c.relname FROM pg_inherits i
        JOIN pg_class c ON c.oid=i.inhrelid WHERE i.inhparent=to_regclass('radio.frame_protocol')
        AND pg_get_indexdef(c.oid,1,true)='protocol_id' AND pg_get_indexdef(c.oid,2,true)='t'
        """).fetchall()
    assert used - {None} and used <= {None, "event_protocol", "event_time", *(n for (n,) in timed)}
    # The first frame has no copy, and then one of every two frames is one.
    assert world.pg.execute(f"SELECT count(*) {query}".encode()).fetchone() == (10_001,)
    world.pg.execute("RESET search_path")
    catch_up(world)
    counted = world.pg.execute("SELECT sum(n) FROM viewer_derived.trunked_hour").fetchone()
    assert counted == (10_001,)


def test_device_and_trunked_counts_agree(world: World) -> None:
    made = trunked.recording("ex-device-frame")
    for offset in (0, 700):
        made.heard(
            "dmr",
            1,
            frequency_hz=data.TRUNKED + offset,
            decoded={"type": "control", "frame_hex": "abcd"},
            parties=[{"role": "device", "scheme": "sensor", "value": "EX-Sensor"}],
            measurements=[{"name": "speed", "unit": "m/s", "value": 2}],
        )
    trunked.install(world.pg, world.folder, made, replica=True)
    client = world.browser()
    for refreshed in (False, True):
        if refreshed:
            catch_up(world)
        [card] = devices(client, "devices")["devices"]
        assert card["receptions"] == card["readings"] == ask(client, "summary")["frames"] == 1


def test_only_matching_tunings_compete(world: World) -> None:
    client = world.browser()
    before = ask(client, "items")["marker"]
    made = trunked.recording("ex-filtered-tunings")
    for offset, second, site in ((0, 1, 2), (700, 1.00002, 2), (900, 0.99998, 3)):
        made.heard(
            "dmr",
            second,
            frequency_hz=data.TRUNKED + offset,
            decoded={
                "type": "control",
                "frame_hex": "abcd",
                "site": site,
                **(trunked.GROUP_FIELDS if offset == 700 else {}),
            },
        )
    trunked.install(world.pg, world.folder, made, replica=True)
    at = trunked.START + timedelta(seconds=1)

    def seen(**filters: Any) -> tuple[list[int], int, int, int]:
        page = ask(client, "items", **filters)
        summary = ask(client, "summary", **filters, marker=page["marker"])
        arrivals = ask(client, "arrivals", **filters, marker=before)
        frozen = ask(client, "items", **filters, marker=before)
        assert not frozen["items"]
        offsets = [row["freq_hz"] - data.TRUNKED for row in page["items"]]
        return offsets, summary["frames"], arrivals["count"], frozen["arrivals"]["count"]

    def compare() -> None:
        assert seen() == ([0], 1, 1, 1)
        # A section boundary cuts the ranked list, not the set of eligible tunings.
        marker = ask(client, "items")["marker"]
        cutoff = paging._Place(paging._open(marker).marker, at + timedelta(microseconds=1))
        section = {"marker": marker, "through": paging._seal(cutoff)}
        assert not ask(client, "items", **section)["items"]
        assert ask(client, "summary", **section)["frames"] == 0
        assert {
            "frequency": seen(freq=data.TRUNKED + 700),
            "group": seen(group=trunked.GROUP),
            "radio": seen(radio=trunked.RADIO),
            "pair": seen(sender=trunked.RADIO, recipient=trunked.GROUP),
            "from": seen(**{"from": (at + timedelta(microseconds=1)).isoformat()}),
            "to": seen(to=at.isoformat()),
            "site": seen(site=3),
        } == {
            "frequency": ([700], 1, 1, 1),
            "group": ([700], 1, 1, 1),
            "radio": ([700], 1, 1, 1),
            "pair": ([700], 1, 1, 1),
            "from": ([700], 1, 1, 1),
            "to": ([900], 1, 1, 1),
            "site": ([900], 1, 1, 1),
        }

    compare()
    catch_up(world)
    compare()


def test_later_lower_tuning_keeps_the_frozen_frame(world: World) -> None:
    made = trunked.recording("ex-later-tuning")
    for second in (1, 2):
        made.heard("dmr", second, decoded={"type": "control", "frame_hex": "abcd"})
    trunked.install(world.pg, world.folder, made, replica=True)
    client = world.browser()
    page = ask(client, "items", limit=1)
    marker = page["marker"]
    assert ask(client, "summary", view="frames", marker=marker)["events"] == 2
    world.pg.execute("""INSERT INTO radio.event(t,freq_hz,uid,event_key_bytes,recording_id,protocol_id,
        decoder_id,kind,checked,frame_type,fields,raw)
        SELECT t,freq_hz-700,md5('example')::uuid,decode(repeat('a',64),'hex'),recording_id,protocol_id,
            decoder_id,kind,checked,frame_type,fields,raw
        FROM radio.event ORDER BY t LIMIT 1""")
    catch_up(world)  # the stored counts have already seen the lower tuning
    frozen = ask(client, "summary", view="frames", marker=marker)
    assert frozen["events"] == 2
    [original] = ask(client, "items", after=page["after"])["items"]
    assert original["freq_hz"] == data.TRUNKED
    assert ask(client, "arrivals", marker=marker) == {"count": 1, "state": "exact"}
    fresh = ask(client, "items")
    assert [r["freq_hz"] for r in fresh["items"]] == [data.TRUNKED, data.TRUNKED - 700]


def test_trunked_half_open_dates(world: World) -> None:
    made = trunked.recording("ex-boundaries")
    for t in (0, 1, 2):
        made.heard("dmr", t, decoded={"type": "control", "slot": 1, **trunked.GROUP_FIELDS})
    trunked.install(world.pg, world.folder, made, replica=True)
    span = {
        "from": (trunked.START + timedelta(seconds=1)).isoformat(),
        "to": (trunked.START + timedelta(seconds=2)).isoformat(),
    }
    found = ask(world.browser(), "items", **span)
    assert len(found["items"]) == 1
    assert found["items"][0]["t"] == "2025-01-05T00:00:01.000000Z"
    assert found["items"][0]["freq_hz"] == data.TRUNKED


def test_trunked_nxdn_voice_uses_both_stored_protocols(world: World) -> None:
    made = trunked.recording("ex-nxdn-voice")
    for channel, mode in enumerate(("dmr", "nxdn48", "nxdn96")):
        made.add("calls", mode, 10 + channel, channel, source="EX-Radio", destination="EX-Group",
            seconds=3, status="audio")  # fmt: skip
    trunked.install(world.pg, world.folder, made, replica=True)
    stored = dict(
        world.pg.execute("""SELECT p.name,e.event_key FROM radio.event e
        JOIN radio.protocol p ON p.id=e.protocol_id WHERE e.kind='call'""")
    )
    assert stored.keys() == {"dmr", "nxdn48", "nxdn96"}
    nxdn_keys = {stored["nxdn48"], stored["nxdn96"]}
    client = world.browser()

    overview = ask(client, "summary", view="overview")
    assert overview["events"] == 3, "unfiltered trunked counts must include both NXDN voice modes"
    assert overview["systems"] == 2
    timeline = ask(client, "items", view="timeline")
    assert {row["key"]: row["system"] for row in timeline["items"]} == {
        stored["dmr"]: "DMR",
        stored["nxdn48"]: "NXDN",
        stored["nxdn96"]: "NXDN",
    }

    scoped = ask(client, "summary", view="channels", system="NXDN")
    assert scoped["total"] == 2
    assert {(row["system"], row["freq_hz"], row["calls"]) for row in scoped["rows"]} == {
        ("NXDN", data.TRUNKED + 12_500, 1),
        ("NXDN", data.TRUNKED + 25_000, 1),
    }
    timeline = ask(client, "items", view="timeline", system="NXDN")
    assert {row["key"] for row in timeline["items"]} == nxdn_keys

    # The importer gives voice identities their mode as a scheme. Leave the public IDs distinct.
    for view, suffix, value in (("handsets", "radio", "EX-Radio"), ("groups", "group", "EX-Group")):
        ranked = ask(client, "summary", view=view, system="NXDN")
        assert {row["who"]["id"]: row["calls"] for row in ranked["rows"]} == {
            f"nxdn48-{suffix}::{value}": 1,
            f"nxdn96-{suffix}::{value}": 1,
        }
    for mode in ("nxdn48", "nxdn96"):
        radio = f"{mode}-radio::EX-Radio"
        result = ask(client, "items", view="timeline", system="NXDN", radio=radio)
        assert [row["key"] for row in result["items"]] == [stored[mode]]


def test_scoped_direction_filters_match_hourly_calls(world: World) -> None:
    made = trunked.recording("ex-scoped-directions")
    group = {"talkgroup": "EX-TG1", "source": "EX-Handset", "group": True}
    for second, system in ((1, 72), (2, 73)):
        made.add(
            "calls",
            "dmr",
            second,
            slot=1,
            seconds=3,
            status="ok",
            decoded={"type": "call", **group, "system": system, "colour": 4},
        )  # fmt: skip
    made.add(
        "calls",
        "dmr",
        3,
        slot=1,
        seconds=3,
        status="ok",
        decoded={
            "type": "call",
            "parties": [
                {
                    "scheme": "dmr-radio",
                    "value": "EX-Handset",
                    "role": "sender",
                    "network": "sys:72",
                },
                {
                    "scheme": "dmr-group",
                    "value": "EX-TG1",
                    "role": "group",
                    "network": "sys:72",
                },
            ],
        },
    )  # fmt: skip
    load(world, made)
    catch_up(world)
    client = world.browser()
    north = "dmr-group:sys%3A72:EX-TG1"
    south = "dmr-group:sys%3A73:EX-TG1"
    radio = "dmr-radio:sys%3A72:EX-Handset"
    for recipient, events in ((north, 2), (south, 1)):
        assert ask(client, "summary", view="timeline", recipient=recipient)["events"] == events
    assert ask(client, "summary", view="timeline", sender=radio)["events"] == 1


def test_scoped_pair_filter_preserves_scoped_endpoints_and_names(world: World) -> None:
    made = trunked.recording("ex-scoped-pairs")
    group = {"talkgroup": "EX-TG1", "source": "EX-Handset", "group": True}
    for second, system in ((1, 72), (2, 73)):
        made.add(
            "calls",
            "dmr",
            second,
            slot=1,
            seconds=3,
            status="ok",
            decoded={"type": "call", **group, "system": system, "colour": 4},
        )  # fmt: skip
    load(world, made)
    catch_up(world)
    client = world.browser()
    north = "dmr-group:sys%3A72:EX-TG1"
    change(client, "name", "Public dispatch", subject="dmr-group::EX-TG1")
    change(client, "name", "North dispatch", subject=north)
    catch_up(world)

    scoped = ask(client, "summary", view="pairs", talkgroup=north)["rows"]
    assert [
        (row["from"]["id"], row["to"]["id"], row["to"]["name"], row["to"]["stored"])
        for row in scoped
    ] == [
        ("dmr-radio::EX-Handset", north, "North dispatch", "North dispatch"),
    ]
    public = ask(client, "summary", view="pairs")["rows"]
    assert [
        (row["from"]["id"], row["to"]["id"], row["to"]["name"], row["to"]["stored"], row["events"])
        for row in public
    ] == [
        ("dmr-radio::EX-Handset", "dmr-group::EX-TG1", "Public dispatch", "Public dispatch", 2),
    ]
