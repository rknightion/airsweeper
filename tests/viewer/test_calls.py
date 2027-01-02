"""Conversations through the real service and database. Every call and word is invented."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from airsweeper import cli, listen_conversations
from airsweeper.config import load as load_config
from airsweeper.viewer.edits import items, store
from airsweeper.viewer.openapi.search import SCHEMAS
from airsweeper.viewer.settings import resolve
from tests.viewer.data import Recording, calls, servers
from tests.viewer.test_edits import World, change
from tests.viewer.test_refresh import catch_up, load, remove

pytestmark = pytest.mark.skipif(
    os.getenv("TEST_PARADEDB") != "1", reason="set TEST_PARADEDB=1 with Docker and the search extra"
)


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[Any, str]]:
    with servers.paradedb() as (_, dsn), servers.connect(dsn) as pg:
        for name in ("read", "edit"):
            pg.execute(f"CREATE ROLE example_{name} LOGIN")
        yield pg, dsn


@pytest.fixture
def world(database: tuple[Any, str], tmp_path: Path) -> Iterator[World]:
    """A database of its own for each test, with the invented conversations in it."""
    tmp_path.chmod(0o700)
    with servers.copy(database[1], "one_test") as dsn, servers.connect(dsn) as pg:
        pg.execute("GRANT CREATE ON DATABASE one_test TO example_edit")
        for name in ("read", "edit"):
            path = tmp_path / f"{name}.dsn"
            path.write_text(dsn.replace("user=postgres", f"user=example_{name}"))
            path.chmod(0o600)
        config = tmp_path / "viewer.toml"
        config.write_text("[viewer]\nread_dsn_file='read.dsn'\nedit_dsn_file='edit.dsn'\n")
        made = World(pg, tmp_path, config, resolve(load_config(config).viewer, tmp_path))
        made.build()
        assert cli.main(["viewer", "migrate", "--config", str(config)]) == cli.OK
        for recording in calls.recordings():
            load(made, recording)
        group(made)
        calls.transcripts(pg, keys(made))
        yield made
        for client in made.clients:
            client.__exit__(None, None, None)


@pytest.fixture
def client(world: World) -> TestClient:
    return world.browser()


def group(world: World) -> None:
    """Group the calls again, as the loader does when a harvest is quiet."""
    with world.pg.transaction():
        world.pg.execute("SET LOCAL search_path=radio,public")
        listen_conversations.rebuild(world.pg, replica=True)
    world.pg.execute("GRANT SELECT ON ALL TABLES IN SCHEMA radio TO example_read,example_edit")


def keys(world: World) -> dict[str, str]:
    """The key of each call by the name of its file, or by its status if it has no file."""
    return {
        Path(mp3).name if mp3 else status: key
        for key, mp3, status in world.pg.execute(
            "SELECT event_key,mp3,status FROM radio.call JOIN radio.event ON id=event_id"
        )
    }


def in_search(client: TestClient) -> list[Any]:
    return client.get("/api/v1/search", params={"kind": "call", "limit": 100}).json()["items"]


def remake(world: World) -> None:
    """Make every row of the search copy again."""
    world.pg.execute("DELETE FROM viewer_derived.loaded WHERE step='search'")
    world.pg.execute("DELETE FROM viewer_derived.search_item")
    catch_up(world)


def ask(client: TestClient, key: str, status: int = 200, **more: Any) -> Any:
    reply = client.get(f"/api/v1/items/{key}/conversation", params=more)
    assert reply.status_code == status, reply.text
    return reply.json()


def test_order_gaps_copies_and_states(world: World, client: TestClient) -> None:
    key = keys(world)
    found = ask(client, key["ex-lamp-three.mp3"])
    one, two, copy, three = (key[f"ex-lamp-{n}.mp3"] for n in ("one", "two", "copy", "three"))
    four = key["audio"]
    assert [call["key"] for call in found["calls"]] == [one, two, copy, three, four]
    assert [call["t"] for call in found["calls"]] == sorted(call["t"] for call in found["calls"])
    assert found["key"] == three
    assert (found["total"], found["copies"]) == (5, 1)
    assert (found["earlier"], found["later"]) == (0, 0)
    copies = {call["key"]: call["copy_of"] for call in found["calls"] if call["copy_of"]}
    assert copies in ({copy: two}, {two: copy})
    # The pauses are the ones between the times that the calls were given.
    gaps = [call["joined"] and round(call["joined"]["gap"], 2) for call in found["calls"]]
    assert gaps[0] is None and gaps[2] is None  # the first call, and the same call heard twice
    assert [gaps[1], gaps[3], gaps[4]] == [1, 1.95, 2]
    assert [call["speaker"]["value"] for call in found["calls"]] == [
        "EX-301", "EX-302", "EX-302", "EX-301", "EX-302",
    ]  # fmt: skip
    assert found["calls"][0]["to"]["value"] == calls.GROUP
    assert [call["audio"] for call in found["calls"]] == ["stored"] * 4 + ["not_stored"]
    assert [call["transcript"]["state"] for call in found["calls"]] == [
        "failed", "waiting", "waiting", "done", "not_possible",
    ]  # fmt: skip
    expected = {"state": "done", "text": calls.WORDS, "model": "model-a", "segments": []}
    assert {name: found["calls"][3]["transcript"][name] for name in expected} == expected
    # The times of its parts, for a player that marks the words that are heard.
    part = {"start": 0.2, "end": 1.5, "text": "bring the lantern", "confidence": None}
    world.pg.execute(
        "UPDATE radio.transcript SET segments=%s WHERE event_key=%s", (Jsonb([part]), three)
    )
    assert ask(client, three)["calls"][3]["transcript"]["segments"] == [part]
    # Only what a page needs: no number of a row and no folder.
    assert "/invented" not in str(found) and "event_id" not in str(found)


def test_every_call_opens_the_same_conversation(world: World, client: TestClient) -> None:
    key = keys(world)
    lamps = [key[name] for name in key if name.startswith("ex-lamp")] + [key["audio"]]
    shown = {tuple(call["key"] for call in ask(client, one)["calls"]) for one in lamps}
    assert len(lamps) == 5 and len(shown) == 1


def test_a_link_works_after_an_earlier_call_arrives(world: World, client: TestClient) -> None:
    three = keys(world)["ex-lamp-three.mp3"]
    before = ask(client, three)
    more = calls.recordings(calls.lamp(45, "zero", source="EX-303"))[0]
    load(world, more, "2")
    assert ask(client, three)["grouping"] is None  # it is alone until the next grouping
    group(world)
    after = ask(client, three)
    assert after["key"] == three
    assert [call["key"] for call in after["calls"]][1:] == [call["key"] for call in before["calls"]]
    assert after["calls"][0]["key"] == keys(world)["ex-lamp-zero.mp3"]
    assert after["start"] < before["start"]
    # So the conversation's own number did change, and no address may hold it.
    [(number,)] = world.pg.execute(
        "SELECT id FROM radio.conversations WHERE start_utc=%s", (after["start"],)
    ).fetchall()
    assert number != before["calls"][0]["key"]


def test_a_call_that_moved_or_went(world: World, client: TestClient) -> None:
    old = keys(world)["ex-lamp-three.mp3"]
    change(client, "favourite", True, old)
    talk = calls.recordings()[0]
    moved = Recording(talk.name, talk.receiver, talk.start, talk.centre)
    for _, row in talk.rows:
        shift = 1000 if row.get("file") == "ex-lamp-three.mp3" else 0
        moved.rows.append(("calls", row | {"sample_offset": row["sample_offset"] + shift}))
    load(world, moved, "2")
    group(world)

    async def follow(conn: Any) -> None:
        await store.lock(conn)
        rows = await conn.execute("SELECT id FROM viewer.item")
        await items.reconcile(conn, [number async for (number,) in rows])

    world.run(follow)
    new = keys(world)["ex-lamp-three.mp3"]
    assert new != old
    assert ask(client, old)["key"] == new
    remove(world, "talk")
    assert ask(client, old, 404)["error"]["code"] == "no_item"


def test_the_range_of_a_search_comes_back(world: World, client: TestClient) -> None:
    three = keys(world)["ex-lamp-three.mp3"]
    q = "lantern from:2025-07-10T18:00 to:2025-07-11"
    found = ask(client, three, q=q)
    early = [call["t"] < found["from"] for call in found["calls"]]
    assert early == [True, True, True, False, False]
    assert found["calls"][-1]["t"] < found["to"]
    assert ask(client, three)["from"] is None
    assert ask(client, three, q='"not closed')["from"] is None


def test_refresh_after_regroup(world: World, client: TestClient) -> None:
    key = keys(world)["ex-lamp-three.mp3"]

    def found(q="lantern"):
        reply = client.get("/api/v1/search", params={"q": q})
        assert reply.status_code == 200
        return key in {item["key"] for item in reply.json()["items"]}

    def metadata():
        assert found("id:dmr-radio::EX-301"), "missing live party match"
        assert found("EX-301")
        assert not found("id:dmr-radio::EX-301 lantern")
        assert not found("said:lantern")

    def copied():
        return world.pg.execute(
            """SELECT b.copied FROM radio.batch b JOIN radio.event e
            ON b.recording_id=e.recording_id AND b.decoder_id=e.decoder_id
            WHERE e.event_key=%s""",
            (key,),
        ).fetchone()[0]

    catch_up(world)
    assert found()
    assert found("id:dmr-radio::EX-301")
    assert found("id:dmr-radio::EX-301 lantern")
    assert found("said:lantern")
    before = copied()
    later = Recording("later", "EX-Receiver-3", calls.SIX, calls.CHANNEL)
    later.add(
        "calls",
        "dmr",
        **calls.lamp(
            1.01, "later", source="EX-301", file="", encrypted=True, status="encrypted-skip"
        ),
    )
    load(world, later)
    group(world)
    assert world.pg.execute(
        "SELECT encrypted FROM radio.event WHERE event_key=%s", (key,)
    ).fetchone() == (True,)
    changed = copied()
    assert changed > before, "recording version did not advance"
    assert not found()
    metadata()
    catch_up(world)
    assert not found()
    metadata()
    assert world.pg.execute(
        """SELECT s.encrypted,s.transcript FROM viewer_derived.search_item s
        JOIN radio.event e ON e.id=s.event WHERE e.event_key=%s""",
        (key,),
    ).fetchone() == (True, None)
    group(world)
    assert copied() == changed


def test_an_encrypted_call_has_details_only(world: World, client: TestClient) -> None:
    [call] = ask(client, keys(world)["encrypted-skip"])["calls"]
    assert call["encrypted"] and call["audio"] == "encrypted"
    assert call["transcript"] == {"state": "not_possible", "text": None, "model": None}
    assert (call["speaker"]["value"], call["to"]["value"]) == ("EX-303", "EX-TG-Shut")
    assert (call["slot"], call["colour"], call["seconds"]) == (2, 5, 9)


@pytest.mark.parametrize("fields", [{"protected": True}, {"decoded": {"protected": True}}])
def test_a_field_can_say_that_a_call_is_encrypted(
    world: World, client: TestClient, fields: dict[str, Any]
) -> None:
    """The words were found before the decoder said so. Neither the panel nor the card has them."""
    three = keys(world)["ex-lamp-three.mp3"]
    catch_up(world)
    assert calls.WORDS in str(ask(client, three)) and "lantern" in str(listed(client))
    world.pg.execute(
        "UPDATE radio.event SET fields=%s WHERE event_key=%s", (json.dumps(fields), three)
    )
    found = ask(client, three)
    [call] = [call for call in found["calls"] if call["key"] == three]
    assert call["encrypted"] and call["audio"] == "encrypted"
    assert call["transcript"] == {"state": "not_possible", "text": None, "model": None}
    assert "lantern" not in str(found) and "lantern" not in str(listed(client))
    rows = [row for row in in_search(client) if row["key"] == three]
    assert [(row["encrypted"], row["text"]) for row in rows] == [(True, None)]
    # A new copy for the search does not get the words at all.
    remake(world)
    held = world.pg.execute(
        "SELECT transcript FROM viewer_derived.search_item WHERE uid=left(%s,32)::uuid", (three,)
    )
    assert held.fetchall() == [(None,)]


@pytest.mark.parametrize("name", ["ex-lamp-three.mp3", "/invented/ex-lamp-three.mp3"])
def test_words_do_not_name_a_stored_file(world: World, client: TestClient, name: str) -> None:
    three = keys(world)["ex-lamp-three.mp3"]
    world.pg.execute(
        "UPDATE radio.transcript SET text=%s WHERE event_key=%s", (f"play {name} now", three)
    )
    found = ask(client, three)
    [call] = [call for call in found["calls"] if call["key"] == three]
    assert call["transcript"]["text"] == "It names a stored file."
    assert name not in str(found)
    remake(world)
    [card] = [card for card in listed(client, q="play") if three in str(card)]
    assert card["found"] == {"text": "It names a stored file.", "at": None}
    [row] = [row for row in in_search(client) if row["key"] == three]
    assert row["text"] == "It names a stored file."
    assert name not in str(listed(client)) + str(in_search(client))
    # The timed parts can say so too, whatever the whole text says.
    part = {"start": 0, "end": 1, "text": f"play {name}"}
    world.pg.execute(
        "UPDATE radio.transcript SET text='play it now',segments=%s WHERE event_key=%s",
        (Jsonb([part]), three),
    )
    found = ask(client, three)
    [call] = [call for call in found["calls"] if call["key"] == three]
    assert call["transcript"]["text"] == "It names a stored file."
    assert "segments" not in call["transcript"] and name not in str(found)


def test_calls_without_a_conversation(world: World, client: TestClient) -> None:
    failed = ask(client, keys(world)["failed"])
    assert failed["grouping"] is None and len(failed["calls"]) == 1
    assert failed["calls"][0]["status"] == "failed"
    # As after a load that has not been grouped yet, and before the very first grouping.
    three = keys(world)["ex-lamp-three.mp3"]
    world.pg.execute("DELETE FROM radio.conversations")
    alone = ask(client, three)
    assert alone["grouping"] is None and [c["key"] for c in alone["calls"]] == [three]
    world.pg.execute("DROP TABLE radio.conversation_members,radio.conversations CASCADE")
    assert ask(client, three)["calls"] == alone["calls"]


def test_why_calls_are_together(world: World, client: TestClient) -> None:
    three = keys(world)["ex-lamp-three.mp3"]
    group = ask(client, three)["grouping"]
    version = listen_conversations.VERSION
    assert group == {"reason": "group", "uncertain": True, "version": version, "limit_seconds": 3}
    night = ask(client, keys(world)["ex-night-late.mp3"])
    assert night["grouping"]["reason"] == "channel" and night["grouping"]["limit_seconds"] == 5
    assert night["calls"][1]["joined"] == {"gap": 4, "uncertain": True}
    assert night["calls"][0]["transcript"]["state"] == "no_speech"
    world.pg.execute("INSERT INTO radio.conversation_limits VALUES('dmr',2.5)")
    assert ask(client, three)["grouping"]["limit_seconds"] == 2.5
    world.pg.execute("UPDATE radio.conversations SET version=version-1")
    old = ask(client, three)["grouping"]
    assert (old["version"], old["limit_seconds"]) == (version - 1, None)


def test_a_long_conversation_comes_in_parts(world: World, client: TestClient) -> None:
    load(world, calls.long())
    group(world)
    middle = keys(world)["ex-long-225.mp3"]
    found = ask(client, middle)
    assert found["total"] == 450 and found["earlier"] and found["later"]
    line = found["calls"]
    while found["earlier"]:
        found = ask(client, line[0]["key"], side="before")
        line = found["calls"] + line
    found = {"later": 1}
    while found["later"]:
        found = ask(client, line[-1]["key"], side="after")
        line += found["calls"]
    names = keys(world)
    assert [call["key"] for call in line] == [names[f"ex-long-{i}.mp3"] for i in range(450)]
    ask(client, middle, 400, side="up")


def test_other_items_and_two_recordings(world: World, client: TestClient) -> None:
    text = world.load("nine", ("invented", 1))["invented"]
    assert ask(client, text)["calls"] == []
    assert ask(client, "0" * 64, 404)["error"]["code"]
    three = keys(world)["ex-lamp-three.mp3"]
    world.pg.execute(
        """WITH r AS (INSERT INTO radio.recording(id,uid,path,radio,stage,start,seconds,centre_hz,rate,setup)
            OVERRIDING SYSTEM VALUE SELECT (SELECT max(id)+1 FROM radio.recording),gen_random_uuid(),
            r.path,r.radio,r.stage,r.start,r.seconds,r.centre_hz,r.rate,r.setup
            FROM radio.recording r JOIN radio.event e ON e.recording_id=r.id
            WHERE e.event_key=%(key)s RETURNING id),
        e AS (INSERT INTO radio.event(id,t,sample_start,freq_hz,uid,event_key_bytes,recording_id,seconds,
            bandwidth_hz,snr_db,level_db,protocol_id,decoder_id,kind,checked,encrypted,frame_type,fields,raw)
            OVERRIDING SYSTEM VALUE SELECT (SELECT max(id)+1 FROM radio.event),e.t,e.sample_start,e.freq_hz,
            e.uid,e.event_key_bytes,r.id,e.seconds,e.bandwidth_hz,e.snr_db,e.level_db,e.protocol_id,e.decoder_id,
            e.kind,e.checked,e.encrypted,e.frame_type,e.fields,e.raw
            FROM radio.event e,r WHERE e.event_key=%(key)s RETURNING id)
        INSERT INTO radio.call(event_id,status,observed_encrypted,observed_available,restricted)
        SELECT id,'audio',false,false,false FROM e""",
        {"key": three},
    )
    both = ask(client, three)
    assert both["several"] and len(both["items"]) == 2 and "calls" not in both
    for place in both["items"]:
        assert ask(client, three, recording=place["recording"])["recording"] == place["recording"]


def test_the_groups_and_radios_of_calls(world: World, client: TestClient) -> None:
    catch_up(world)
    change(client, "name", "Lamp team", subject=f"dmr-group::{calls.GROUP}")
    path = "/api/v1/calls/choices"
    every = client.get(path).json()
    assert {one["type"] for one in every["types"]} == {"dmr", "nfm"}
    assert [one["value"] for one in every["talkgroups"]] == [calls.GROUP, "EX-TG-Shut"]
    assert {one["value"] for one in every["radios"]} == {"EX-301", "EX-302", "EX-303"}
    for text in ("lamp", calls.GROUP, calls.GROUP.lower()):
        named = client.get(path, params={"talkgroup": text}).json()
        assert [one["name"] for one in named["talkgroups"]] == ["Lamp team"]
        assert "radios" not in named
    assert client.get(path, params={"radio": calls.GROUP}).json()["radios"] == []
    assert (
        client.get(path, params={"radio": "EX-301"}).json()["radios"][0]["id"]
        == "dmr-radio::EX-301"
    )


def test_access_codes_on_cards_turns_filters_and_choices(world: World, client: TestClient) -> None:
    """Cards and turns expose access codes, and each code filters conversations."""
    made = Recording("access-codes", "EX-Receiver-9", calls._at(19), 452_000_000)
    made.add(
        "calls", "nxdn", 1, seconds=4, status="audio", file="ex-ran.mp3", ran=19,
        slot=1, talkgroup="EX-TG-Ran", group=True, source="EX-401",
    )  # fmt: skip
    made.add(
        "calls", "p25", 20, seconds=4, status="audio", file="ex-nac.mp3", nac=293,
        talkgroup="EX-TG-Nac", group=True, source="EX-402",
    )  # fmt: skip
    made.add(
        "calls", "tetra", 40, seconds=4, status="audio", file="ex-net.mp3", mcc=1, mnc=2,
        talkgroup="EX-TG-Tetra", group=True, source="EX-403",
    )  # fmt: skip
    load(world, made)
    group(world)
    catch_up(world)
    key = keys(world)
    cards = listed(client)
    by_file = {
        name: next(card for card in cards if key[name] in members(card))
        for name in ("ex-ran.mp3", "ex-nac.mp3", "ex-net.mp3")
    }
    assert (by_file["ex-ran.mp3"]["slot"], by_file["ex-ran.mp3"]["ran"]) == (1, 19)
    assert by_file["ex-nac.mp3"]["nac"] == 293
    assert by_file["ex-net.mp3"]["network"] == "1:2"
    assert "ran" not in by_file["ex-nac.mp3"]
    turn = ask(client, key["ex-ran.mp3"])["calls"][0]
    assert (turn["slot"], turn["ran"]) == (1, 19)
    assert ask(client, key["ex-net.mp3"])["calls"][0]["network"] == "1:2"
    for query, name in (
        ("field.ran=19", "ex-ran.mp3"),
        ("field.nac=293", "ex-nac.mp3"),
        ("field.network=1:2", "ex-net.mp3"),
    ):
        found = listed(client, 1, q=query)
        assert [card["key"] for card in found] == [key[name]], query
        count = client.get(f"{LIST}/count", params={"q": query}).json()
        assert (count["count"], count["state"]) == (1, "exact")
    change(client, "tag", True, key["ex-ran.mp3"], tag="Example access")
    choices = client.get("/api/v1/calls/choices").json()
    assert {"receiver": "EX-Receiver-9", "calls": 3} in choices["receivers"]
    assert {"tag": "Example access", "calls": 1} in choices["tags"]
    assert {"value": "19", "calls": 1} in choices["access"]["ran"]
    assert {"value": "293", "calls": 1} in choices["access"]["nac"]
    assert {"value": "1:2", "calls": 1} in choices["access"]["network"]


LIST = "/api/v1/calls/conversations"


def listed(client: TestClient, limit: int = 50, **more: Any) -> list[dict[str, Any]]:
    """Every card, page by page."""
    cards, after = [], None
    while True:
        asked = more | {"limit": limit} | ({"after": after} if after else {})
        reply = client.get(LIST, params=asked)
        assert reply.status_code == 200, reply.text
        page = reply.json()
        assert len(page["items"]) <= limit
        cards += page["items"]
        after = page["after"]
        if not after:
            return cards


def transcript_item(client: TestClient, call: str) -> list[dict]:
    reply = client.get(f"/api/v1/items/{call}")
    assert reply.status_code == 200
    return reply.json()["transcripts"]


def transcript_turn(client: TestClient, call: str) -> dict:
    return next(row["transcript"] for row in ask(client, call)["calls"] if row["key"] == call)


def test_transcript_quality(world: World, client: TestClient) -> None:
    key = keys(world)
    done, failed = (key[f"ex-lamp-{name}.mp3"] for name in ("three", "one"))
    segments = [{"start": 0.25, "end": 1.5, "text": "bring the lantern", "confidence": 0.375}]
    started = "2025-07-11T09:00:00.000000Z"
    world.pg.execute(
        "UPDATE radio.transcript SET score=0,segments=%s,attempts=2,run_started=%s WHERE event_key=%s",
        (Jsonb(segments), started, done),
    )

    [item_reading] = transcript_item(client, done)
    quality = {"score": 0, "attempts": 2, "run_started": started}
    for reading in (transcript_turn(client, done), item_reading):
        assert all(reading.get(name) == value for name, value in quality.items()), (
            "stored model quality was omitted"
        )
        assert reading["segments"] == segments
    catch_up(world)
    [card] = listed(client, q="has:transcript")
    assert card["key"] == done
    reading = card["transcript"]
    assert reading["model"] == "model-a"
    assert all(reading.get(name) == value for name, value in quality.items())
    assert reading["segments"] == [{"start": 0.25, "end": 1.5, "confidence": 0.375}]

    [item_reading] = transcript_item(client, failed)
    for reading in (transcript_turn(client, failed), item_reading):
        assert (reading["state"], reading["attempts"], reading["failure"]) == (
            "failed", 1, "timeout",
        )  # fmt: skip
    world.pg.execute(
        "UPDATE radio.transcript SET failure='could not open /invented/ex-failed.mp3' WHERE event_key=%s",
        (failed,),
    )
    hidden = "It names a stored file."
    assert transcript_turn(client, failed)["failure"] == hidden
    assert transcript_item(client, failed)[0]["failure"] == hidden

    # A missing or non-finite score must not be mistaken for a numeric score of zero.
    world.pg.execute("UPDATE radio.transcript SET score='NaN' WHERE event_key=%s", (done,))
    assert transcript_turn(client, done).get("score") is None
    assert transcript_item(client, done)[0].get("score") is None
    segments[0]["text"] = "play ex-lamp-three.mp3"
    world.pg.execute(
        "UPDATE radio.transcript SET segments=%s WHERE event_key=%s", (Jsonb(segments), done)
    )
    assert "segments" not in transcript_turn(client, done)
    [item_reading] = transcript_item(client, done)
    assert "segments" not in item_reading and "ex-lamp-three.mp3" not in str(item_reading)


def test_transcript_queue_projection(world: World, client: TestClient) -> None:
    key = keys(world)
    done, pending = (key[f"ex-lamp-{name}.mp3"] for name in ("three", "two"))
    world.pg.execute(
        """UPDATE radio.call SET historical_reason='accepted_without_observations',
            observed_encrypted=NULL,observed_available=NULL FROM radio.event e
            WHERE e.id=event_id AND e.event_key=%s""",
        (pending,),
    )
    world.pg.execute("UPDATE radio.event SET fields='{}' WHERE event_key=%s", (pending,))
    assert transcript_turn(client, pending)["state"] == "waiting", (
        "missing encryption metadata must not block a clear historical digital call"
    )
    for verdict in (None, False):
        world.pg.execute(
            "UPDATE radio.event SET fields=%s WHERE event_key=%s",
            (Jsonb({"encrypted": verdict}), pending),
        )
        assert transcript_turn(client, pending)["state"] == "waiting"
    world.pg.execute(
        """UPDATE radio.call SET restricted=true FROM radio.event e
            WHERE e.id=event_id AND e.event_key=ANY(%s)""",
        ([done, pending],),
    )
    assert transcript_turn(client, pending)["state"] == "not_possible"
    assert transcript_turn(client, done) == {"state": "not_possible", "text": None, "model": None}
    assert transcript_item(client, done) == []


def test_transcript_states(world: World, client: TestClient) -> None:
    key = keys(world)
    three = key["ex-lamp-three.mp3"]
    states = {row["key"]: row["transcript"] for row in in_search(client)}
    assert states[three] == "done"
    assert states[key["ex-lamp-one.mp3"]] == "failed"
    assert states[key["ex-lamp-two.mp3"]] == "waiting"
    assert states[key["ex-night-late.mp3"]] == "no_speech"
    assert states[key["encrypted-skip"]] == "not_allowed"
    world.pg.execute("UPDATE radio.transcript SET state='done',text='   ' WHERE state='no speech'")
    [card] = listed(client, q="has:transcript")
    assert (card["key"], card["transcribed"]) == (three, 1)
    assert card["first_words"] is None  # status does not bypass the preview index
    world.pg.execute("UPDATE radio.call SET audio_seconds=0.01")
    assert {row["transcript"] for row in in_search(client)} == {"not_allowed"}
    assert not listed(client, q="has:transcript")


def _finish_transcript(world: World, call: str) -> None:
    world.pg.execute(
        "UPDATE radio.transcript SET state='done',text='a lantern',failure=NULL WHERE event_key=%s",
        (call,),
    )


@pytest.mark.parametrize("path", ["/api/v1/search", LIST])
@pytest.mark.parametrize("punctuation", [False, True])
def test_transcript_arrivals(
    world: World, client: TestClient, path: str, punctuation: bool
) -> None:
    key = keys(world)
    late, three, one = (
        key[name] for name in ("ex-night-late.mp3", "ex-lamp-three.mp3", "ex-lamp-one.mp3")
    )

    _finish_transcript(world, late)
    if punctuation:
        world.pg.execute(
            "UPDATE radio.transcript SET state='done',text='...',failure=NULL WHERE event_key=%s",
            (one,),
        )
    query = {"filter": json.dumps({"has": ["transcript"]})}
    reply = client.get(path, params={**query, "limit": 1})
    assert reply.status_code == 200, reply.text
    first = reply.json()
    assert [row["key"] for row in first["items"]] == [late]
    assert first["after"]
    # A second reading of an existing match must neither hide it nor count as an arrival.
    world.pg.execute(
        """INSERT INTO radio.transcript(event_key,model,version,state,text,attempts,
            priority,settings,run_started,source,digest)
            VALUES(%s,'model-b','1','done','lantern',1,2,'{}',now(),'example','example')""",
        (three,),
    )
    _finish_transcript(world, one)  # older than the cursor, in the same conversation as three
    second = client.get(path, params={**query, "after": first["after"]}).json()
    assert [row["key"] for row in second["items"]] == [three]
    assert second["complete"] and second["marker"] == first["marker"]
    if path == LIST:
        assert second["items"][0]["transcribed"] == 1
    held = {"q": "has:transcript", "marker": first["marker"]}
    assert client.get(path + "/count", params=held).json()["count"] == 2
    assert client.get(path + "/arrivals", params=held).json() == {"count": 1, "state": "exact"}
    fresh = client.get(path, params=query).json()["items"]
    if path == LIST:
        assert [(row["key"], row["transcribed"]) for row in fresh] == [(late, 1), (one, 2)]
    else:
        assert [row["key"] for row in fresh] == [late, three, one]


def members(card: dict[str, Any]) -> set[str]:
    return {one["key"] for one in card["members"]}


def groups(world: World, where: str = "true") -> list[set[str]]:
    """The calls of each conversation with a call that fits, newest such call first, copies left out."""
    rows = world.pg.execute(
        f"""SELECT array_agg(e.event_key) FILTER (WHERE m.copy_of IS NULL),max(e.t) FILTER (WHERE {where}) AS newest
        FROM radio.event e LEFT JOIN radio.conversation_members m ON m.call=e.id JOIN radio.call c ON c.event_id=e.id
        GROUP BY coalesce(m.conversation,e.id::text) HAVING bool_or({where}) ORDER BY newest DESC""".encode()
    )
    return [set(keys) for keys, _ in rows]


def test_oldest_conversation_first(world: World, client: TestClient) -> None:
    catch_up(world)
    first = client.get(LIST, params={"sort": "oldest", "limit": 1}).json()
    assert keys(world)["ex-lamp-one.mp3"] in members(first["items"][0]), "oldest sort ignored"
    assert first["sort"] == "oldest"


def test_conversation_orders_and_cursors(world: World, client: TestClient) -> None:
    catch_up(world)
    key = keys(world)
    lamp, night = key["ex-lamp-one.mp3"], key["ex-night-late.mp3"]
    shut, failed = key["encrypted-skip"], key["failed"]
    # Four four-second turns tie two eight-second turns. Counting the extra
    # reception or measuring elapsed time would wrongly put Lamp first.
    world.pg.execute("UPDATE radio.call SET audio_seconds=0.5 WHERE status='failed'")
    expected = {
        "newest": [night, failed, shut, lamp],
        "oldest": [lamp, shut, failed, night],
        "longest": [night, lamp, shut, failed],
        "shortest": [failed, shut, night, lamp],
        "most_calls": [lamp, night, failed, shut],
    }
    assert client.get(LIST).json()["sort"] == "newest"
    for order, wanted in expected.items():
        cards = listed(client, limit=1, sort=order)
        assert [card["key"] for card in cards] == wanted, order
        first = client.get(LIST, params={"sort": order, "limit": 2}).json()
        assert first["sort"] == order and first["after"]
        for changed in (
            {"sort": "oldest" if order == "newest" else "newest"},
            {"sort": order, "q": "lantern"},
        ):
            reply = client.get(LIST, params={"after": first["after"], **changed})
            assert reply.status_code == 409 and reply.json()["error"]["code"] == "other_search"
    bad = client.get(LIST, params={"sort": "unknown"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "bad_sort"

    # The time cut leaves two matching Lamp calls (eight seconds), not four.
    visible = json.dumps({"from": "2025-07-10T17:00:00Z", "call_visibility": "visible"})
    cards = listed(client, limit=1, sort="longest", filter=visible)
    assert [(card["key"], card["matching"]) for card in cards] == [
        (night, 2),
        (shut, 1),
        (key["ex-lamp-three.mp3"], 2),
    ]
    assert [card["key"] for card in listed(client, 1, sort="most_calls", filter=visible)] == [
        night,
        key["ex-lamp-three.mp3"],
        shut,
    ]


def test_conversation_matching_seconds(world: World, client: TestClient) -> None:
    key = keys(world)
    one, two, three, late = (
        key[f"ex-{name}.mp3"] for name in ("lamp-one", "lamp-two", "lamp-three", "night-late")
    )
    [copy] = [call for call in ask(client, two)["calls"] if call["copy_of"]]
    # Keep the groups but give the receptions different measured durations.
    lengths = {
        one: 40,
        copy["copy_of"]: 1.23456,
        copy["key"]: 5.75,
        three: None,
        key["audio"]: None,
        late: 8,
        key["ex-night-early.mp3"]: -1,
        key["failed"]: None,
    }
    for call, length in lengths.items():
        world.pg.execute(
            "UPDATE radio.call SET audio_seconds=%s FROM radio.event e "
            "WHERE event_id=e.id AND e.event_key=%s",
            (length, call),
        )
    world.pg.execute("UPDATE radio.event SET seconds=40 WHERE event_key=%s", (one,))
    world.pg.execute(
        "UPDATE radio.event SET seconds=NULL WHERE event_key=ANY(%s)",
        ([key["audio"], key["failed"]],),
    )
    catch_up(world)

    # Lamp has 5.23456 matching seconds (1.23456 measured, 4 from the event, 0 unknown).
    # Counting the unmatched first turn, or counting both copies, puts it ahead of Night.
    # Night's invalid negative length must not subtract from its known eight seconds.
    filtered = json.dumps({"from": "2025-07-10T16:59:55Z", "encrypted": False})
    expected = [(late, 8), (two, 5.23456), (key["failed"], 0)]
    for order, wanted in (("longest", expected), ("shortest", expected[::-1])):
        cards = listed(client, limit=1, sort=order, filter=filtered)
        assert [(card["key"], card.get("matching_seconds")) for card in cards] == wanted, (
            "cards must expose the audio total used for ranking"
        )
        by_key = {card["key"]: card for card in cards}
        assert (by_key[two]["seconds"], by_key[two]["calls"], by_key[two]["matching"]) == (40, 4, 3)
        assert by_key[late]["seconds"] == 20

    only_copy = {
        "from": "2025-07-10T16:59:55Z",
        "to": "2025-07-10T16:59:56Z",
        "recordings": [copy["recording"]],
    }
    [card] = listed(client, sort="longest", filter=json.dumps(only_copy))
    assert (card["key"], card["matching_seconds"]) == (copy["key"], 5.75)
    for order in ("newest", "oldest", "most_calls"):
        rows = listed(client, sort=order, filter=filtered)
        assert rows and all("matching_seconds" not in row for row in rows)

    spec = client.get("/api/v1/openapi.json").json()["components"]["schemas"]["ConversationCard"]
    assert "matching_seconds" not in spec["required"]
    duration = spec["properties"]["matching_seconds"]
    assert (duration["type"], duration["minimum"]) == ("number", 0)


def test_transcript_arrival_keeps_conversation_orders(world: World, client: TestClient) -> None:
    key = keys(world)
    late, three, one = (
        key[name] for name in ("ex-night-late.mp3", "ex-lamp-three.mp3", "ex-lamp-one.mp3")
    )

    _finish_transcript(world, late)
    # One eight-second match and one four-second match. Ties favour the newer call.
    expected = {
        "newest": (late, three),
        "oldest": (three, late),
        "longest": (late, three),
        "shortest": (three, late),
        "most_calls": (late, three),
    }
    query = {"q": "has:transcript", "limit": 1}
    pages = {order: client.get(LIST, params={**query, "sort": order}).json() for order in expected}
    _finish_transcript(world, one)  # Lamp now wins by count, but only in a fresh list.
    for order, (first, second) in expected.items():
        page = pages[order]
        assert page["after"] and [row["key"] for row in page["items"]] == [first]
        params = {**query, "sort": order, "after": page["after"]}
        rest = client.get(LIST, params=params).json()
        assert rest["complete"] and rest["marker"] == page["marker"] and rest["sort"] == order
        assert [(row["key"], row["transcribed"]) for row in rest["items"]] == [(second, 1)]
    fresh = listed(client, **query, sort="most_calls")
    assert [(row["key"], row["matching"]) for row in fresh] == [(one, 2), (late, 1)]


def test_during_conversation_contract(world: World, client: TestClient) -> None:
    made = Recording("joined", "EX-Receiver-1", calls._at(21), calls.CHANNEL)
    made.add("calls", "dmr", 10, seconds=4, slot=1, status="audio", file="ex-joined.mp3")
    for n in range(100):
        made.heard("dmr", 10 + n / 100, decoded={"text": f"example {n}"})
    made.heard("dmr", 14, decoded={"text": "blue lantern", "slot": 1})
    load(world, made)
    group(world)
    key = keys(world)
    joined = key["ex-joined.mp3"]
    query = {"during": "lantern", "limit": 1}
    first = client.get(LIST, params=query).json()
    assert first["during"] == "lantern" and first["next"] == 1
    [hit] = first["items"]
    assert (hit["key"], hit["kind"], hit["text"]) == (joined, "message", "blue lantern")
    rest = client.get(LIST, params=query | {"offset": first["next"]}).json()
    assert rest["next"] is None
    [spoken] = rest["items"]
    assert (spoken["key"], spoken["kind"]) == (key["ex-lamp-three.mp3"], "transcript")
    assert "messages" not in ask(client, joined)
    panel = ask(client, joined, messages="1", during="lantern")
    assert [note["text"] for note in panel["messages"]] == [f"example {n}" for n in range(100)]
    assert panel["more_messages"] and panel["message_match"]["text"] == "blue lantern"


def test_during_rejects_card_options(world: World, client: TestClient) -> None:
    for params in (
        {"offset": "1"},
        {"messages": "1"},
        {"during": "lantern", "after": "cursor"},
        {"during": "lantern", "sort": "longest"},
        {"during": "lantern", "sort": "unknown"},
    ):
        reply = client.get(LIST, params=params)
        assert reply.status_code == 400, "incompatible conversation options ignored"
    key = keys(world)["ex-lamp-three.mp3"]
    ask(client, key, status=400, during="lantern")
    ask(client, key, status=400, messages="invalid")


def test_conversation_sort_timeout(world: World, client: TestClient) -> None:
    with world.pg.transaction():
        world.pg.execute("LOCK radio.call IN ACCESS EXCLUSIVE MODE")
        reply = client.get(LIST, params={"sort": "longest"})
    assert reply.status_code == 400 and reply.json()["error"]["code"] == "sort_timeout"


def test_regroup_expires_conversation_orders(world: World, client: TestClient) -> None:
    catch_up(world)
    pages = [
        {
            "sort": order,
            "after": client.get(LIST, params={"sort": order, "limit": 1}).json()["after"],
        }
        for order in ("newest", "oldest", "longest", "shortest", "most_calls")
    ]
    change(client, "boundary", "start", keys(world)["ex-lamp-three.mp3"], was=None)
    group(world)
    for page in pages:
        reply = client.get(LIST, params=page)
        assert reply.status_code == 410 and reply.json()["error"]["code"] == "list_expired"


def test_boundary_survives_regroup_and_undo(world: World, client: TestClient) -> None:
    catch_up(world)
    key = keys(world)
    one, three = key["ex-lamp-one.mp3"], key["ex-lamp-three.mp3"]
    old = ask(client, one)["calls"]
    made = change(client, "boundary", "start", three, was=None)
    group(world)
    other = world.browser()
    assert [row["key"] for row in ask(other, one)["calls"]] == [row["key"] for row in old[:3]]
    assert ask(other, three)["calls"][0]["boundary"] == "start"
    [card] = listed(other, q="lantern")
    assert members(card) == {three, key["audio"]}
    assert [m["sound"] for m in card["members"]] == [True, False]
    assert client.post(f"{LIST}/freeze", json={"q": "lantern"}).json()["items"] == 2
    assert client.get(f"{LIST}/count").json()["count"] == len(groups(world)) + 1
    assert [members(row) for row in listed(client, 1)] == [members(row) for row in listed(other)]
    join = {"key": one, "recording": old[0]["recording"]}
    change(other, "boundary", join, three, was=None, status=409)
    joined = change(other, "boundary", join, three, was="start")
    assert ask(client, one)["total"] == 5
    assert client.get(f"/api/v1/changes/{joined['id']}").json()["changes"][0]["before"] == "start"
    for edit, action, total in ((joined, "undo", 3), (made, "undo", 5), (made, "redo", 3)):
        assert client.post(f"/api/v1/changes/{edit['id']}/{action}", json={}).status_code == 200
        assert ask(other, one)["total"] == total


def test_download_follows_hand_grouping(world: World, client: TestClient) -> None:
    from airsweeper.viewer import joined
    from airsweeper.viewer.db import Database
    from tests.viewer.test_refresh import on

    key = keys(world)
    one, three = key["ex-lamp-one.mp3"], key["ex-lamp-three.mp3"]

    def download(call: str) -> list[str]:
        async def turns(db: Database) -> list[str]:
            async with db.read() as conn:
                return [row[0] for row in await joined.turns(conn, call, "")]

        return on(world, turns)

    original = download(one)
    assert len(original) == 4
    change(client, "boundary", "start", three, was=None)
    assert download(one) == original[:2], "download ignored split"
    assert download(three) == original[2:]
    pair = {"key": one, "recording": ask(client, one)["calls"][0]["recording"]}
    change(client, "boundary", pair, three, was="start")
    assert download(three) == original


def test_boundary_join_keeps_its_pair(world: World, client: TestClient) -> None:
    key = keys(world)
    one, shut = key["ex-lamp-one.mp3"], key["encrypted-skip"]
    call = ask(client, one)["calls"][0]
    pair = {"key": one, "recording": call["recording"]}
    change(client, "boundary", pair, key["ex-night-late.mp3"], was=None, status=400)
    change(client, "boundary", pair, shut, was=None, status=409)
    change(client, "boundary", pair, shut, was=None, confirm=True)
    catch_up(world)
    mixed = next(row for row in listed(client) if shut in members(row))
    assert mixed["some_encrypted"] and mixed["sound"]
    assert not next(row for row in mixed["members"] if row["key"] == shut)["sound"]
    extra = calls.lamp(72, "between", source="EX-303")
    load(world, calls.recordings(extra)[0], "2")
    group(world)
    after = ask(world.browser(), shut)["calls"]
    assert [row["key"] for row in after][-2:] == [keys(world)["ex-lamp-between.mp3"], shut]
    assert after[0]["key"] == one and after[-1]["audio"] == "encrypted"
    without = calls.recordings(extra)[0]
    without.rows[:] = [row for row in without.rows if row[1].get("file") != "ex-lamp-one.mp3"]
    load(world, without, "3")
    group(world)
    assert ask(client, shut)["total"] == 1
    change(client, "boundary", pair, shut, was=pair, confirm=True, status=404)
    load(world, calls.recordings(extra)[0], "4")
    group(world)
    assert ask(client, shut)["total"] == len(after)


def test_boundary_needs_write_access_and_one_visible_target(
    world: World, client: TestClient
) -> None:
    key = keys(world)["ex-lamp-three.mp3"]
    change(client, "boundary", "start", key, status=400)
    change(client, "boundary", "start", key, was=None, selection="bad", status=400)
    change(client, "boundary", "start", key, was=None, items=1, status=400)
    change(client, "boundary", "start", key, was=None)
    world.settings = replace(world.settings, edit_dsn="")
    reader = world.browser()
    change(reader, "boundary", None, key, was="start", status=403)
    assert ask(reader, key)["total"] == 2
    change(client, "boundary", None, key, was="start")
    assert ask(reader, key)["total"] == 5


@pytest.mark.parametrize("limit", [1, 2, 50])
def test_a_conversation_is_listed_once(world: World, client: TestClient, limit: int) -> None:
    catch_up(world)
    key = keys(world)
    cards = listed(client, limit)
    assert [members(card) for card in cards] == groups(world)
    main = next(card for card in cards if key["ex-lamp-three.mp3"] in members(card))
    assert (main["calls"], main["matching"], len(main["members"])) == (4, 4, 4)
    assert key["ex-lamp-copy.mp3"] not in members(main) or key["ex-lamp-two.mp3"] not in members(
        main
    )
    assert [who["value"] for who in main["speakers"]] == ["EX-301", "EX-302"]
    assert (main["to"]["value"], main["freq_hz"], main["type"]) == (
        calls.GROUP,
        calls.CHANNEL,
        "dmr",
    )
    assert main["start"].startswith("2025-07-10T16:59:50")
    assert round(main["seconds"], 1) == 21  # from 50 s to the end of the call at 67 s
    assert main["first_words"] == calls.WORDS and main["found"] is None and main["sound"]
    # Only what a page needs: no number of a row and no folder.
    assert "/invented" not in str(cards) and "event" not in str(cards)


@pytest.mark.parametrize(
    ("asked", "where"),
    [
        ({"identities": [{"id": "dmr-radio::EX-301"}]}, "e.id IN (SELECT x.event_id FROM radio.event_party x JOIN radio.party p ON p.id=x.party_id WHERE p.value='EX-301')"),
        ({"fields": [{"name": "status", "value": "failed"}]}, "c.status='failed'"),
        ({"encrypted": True}, "e.encrypted"),
        ({"seconds": {"low": 8, "high": 9}}, "e.seconds>=8 AND e.seconds<9"),
        ({"to": "2025-07-10T17:00:00Z"}, "e.t<'2025-07-10T17:00:00Z'"),
    ],
)  # fmt: skip
def test_a_filter_means_a_conversation_with_such_a_call(
    world: World, client: TestClient, asked: dict[str, Any], where: str
) -> None:
    catch_up(world)
    wanted = groups(world, where)
    assert wanted
    cards = listed(client, 1, filter=json.dumps(asked))
    assert [members(card) for card in cards] == wanted
    count = client.get(f"{LIST}/count", params={"filter": json.dumps(asked)}).json()
    assert (count["count"], count["state"]) == (len(wanted), "exact")
    fits = [
        number
        for (number,) in world.pg.execute(
            f"""SELECT count(DISTINCT coalesce(m.copy_of,e.id)) FROM radio.event e JOIN radio.call c ON c.event_id=e.id
            LEFT JOIN radio.conversation_members m ON m.call=e.id WHERE {where}
            GROUP BY coalesce(m.conversation,e.id::text) ORDER BY max(e.t) DESC""".encode()
        )
    ]
    assert [card["matching"] for card in cards] == fits


def test_first_count_uses_the_call_list_at_its_marker(world: World) -> None:
    """New ungrouped calls count once, without looking up each event to get its time."""
    world.pg.execute("ALTER ROLE example_read IN DATABASE one_test SET lock_timeout='300ms'")
    client = world.browser()
    before = len(groups(world))
    marker = client.get(LIST, params={"limit": 1}).json()["marker"]
    late = Recording("ungrouped", "EX-Receiver-1", calls._at(23, 30), calls.CHANNEL)
    late.add("calls", "nfm", 5, 6, seconds=3, status="audio", file="ex-later.mp3")
    load(world, late)
    latest = client.get(LIST, params={"limit": 1}).json()["marker"]
    with world.pg.transaction():
        world.pg.execute("LOCK radio.event IN ACCESS EXCLUSIVE MODE")
        for edge, wanted in ((marker, before), (latest, before + 1)):
            params = {"filter": '{"kinds":["call"]}', "marker": edge}
            reply = client.get(f"{LIST}/count", params=params)
            assert reply.json() == {"count": wanted, "state": "exact", "after": None}


def test_count_can_finish_when_the_call_list_is_busy(world: World, client: TestClient) -> None:
    """A timeout in the quick count must leave the snapshot usable for the ordinary walk."""
    wanted = len(groups(world))
    marker = client.get(LIST, params={"limit": 1}).json()["marker"]
    with world.pg.transaction():
        world.pg.execute("LOCK radio.call IN ACCESS EXCLUSIVE MODE")
        result = client.get(f"{LIST}/count", params={"marker": marker}).json()
    if result.get("after"):
        result = client.get(f"{LIST}/count", params={"after": result["after"]}).json()
    assert result == {"count": wanted, "state": "exact", "after": None}


def test_paging_holds_while_calls_arrive(world: World, client: TestClient) -> None:
    catch_up(world)
    before = groups(world)
    first = client.get(LIST, params={"limit": 1}).json()
    assert members(first["items"][0]) == before[0]
    # The last conversation gets a new call that is newer than all, and everything is grouped again.
    late = Recording("later", "EX-Receiver-1", calls._at(23, 30), calls.CHANNEL)
    late.add("calls", "nfm", 5, 6, seconds=3, status="audio", file="ex-later.mp3")
    load(world, late)
    more = Recording("more", "EX-Receiver-1", calls._at(16, 59), calls.CHANNEL)
    more.add("calls", "dmr", **calls.lamp(45, "zero", source="EX-303"))
    load(world, more)
    group(world)
    catch_up(world)
    seen, after = [members(first["items"][0])], first["after"]
    while after:
        page = client.get(LIST, params={"limit": 1, "after": after}).json()
        seen += [members(card) for card in page["items"]]
        after = page["after"]
    key = keys(world)
    new = {key["ex-later.mp3"], key["ex-lamp-zero.mp3"]}
    assert [one - new for one in seen] == before, "a conversation came twice, moved or went"
    assert any(key["ex-lamp-zero.mp3"] in one for one in seen)
    marker = {"marker": first["marker"]}
    assert client.get(f"{LIST}/arrivals", params=marker).json() == {"count": 2, "state": "exact"}
    assert client.get(f"{LIST}/count", params=marker).json()["count"] == len(before)
    assert [members(card) for card in listed(client, 1)] == groups(world)


@pytest.mark.parametrize("order", ["newest", "longest"])
def test_a_new_call_does_not_move_a_card_that_is_still_to_come(
    world: World, client: TestClient, order: str
) -> None:
    """The older conversation goes on after the first page. It keeps its place in this list."""
    catch_up(world)
    first = client.get(LIST, params={"limit": 1, "sort": order}).json()
    more = Recording("more", "EX-Receiver-1", calls._at(16, 59), calls.CHANNEL)
    more.add("calls", "dmr", **calls.lamp(73, "five", source="EX-301"))
    load(world, more)
    group(world)
    catch_up(world)
    rest = []
    after = first["after"]
    while after:
        page = client.get(LIST, params={"limit": 1, "after": after, "sort": order}).json()
        rest += page["items"]
        after = page["after"]
    key = keys(world)
    main = [card for card in rest if key["ex-lamp-three.mp3"] in members(card)]
    assert len(main) == 1 and main[0]["calls"] == 5 and main[0]["matching"] == 4


def test_a_match_in_a_copy_shows_its_words(world: World, client: TestClient) -> None:
    key = keys(world)
    three, two = key["ex-lamp-three.mp3"], key["ex-lamp-two.mp3"]
    conversation = ask(client, three)
    [copy] = [call for call in conversation["calls"] if call["copy_of"]]
    assert copy["copy_of"] in (two, key["ex-lamp-copy.mp3"])
    world.pg.execute(
        """INSERT INTO radio.transcript(event_key,model,version,state,text,attempts,priority,settings,
            run_started,source,digest)
        VALUES(%s,'model-a','1','done',%s,1,1,'{}',now(),'example','example')""",
        (copy["key"], "so " * 80 + "the copper kettle is on"),
    )
    catch_up(world)
    [card] = listed(client, q="copper")
    assert "matching_seconds" not in card
    assert listed(client, q="copper", sort="longest") == [card | {"matching_seconds": 4.0}]
    assert card["key"] == copy["key"] and copy["key"] not in members(card)
    assert (card["calls"], card["matching"]) == (4, 1)
    start, end = card["found"]["at"]
    assert card["found"]["text"][start:end] == "copper"
    assert card["found"]["text"].startswith("…") and card["found"]["text"].endswith("kettle is on")
    mine = next(call for call in ask(client, copy["key"])["calls"] if call["key"] == copy["key"])
    assert mine["copy_of"] and "copper kettle" in mine["transcript"]["text"]


def test_an_encrypted_conversation_has_details_only(world: World, client: TestClient) -> None:
    world.pg.execute(
        """INSERT INTO radio.transcript(event_key,model,version,state,text,attempts,priority,settings,
            run_started,source,digest)
        VALUES(%s,'model-a','1','done','a hidden saucepan',1,1,'{}',now(),'example','example')""",
        (keys(world)["encrypted-skip"],),
    )
    catch_up(world)
    [card] = listed(client, filter='{"encrypted":true}')
    assert card["encrypted"] and not card["sound"]
    assert card["first_words"] is None and card["found"] is None
    assert (card["speakers"][0]["value"], card["to"]["value"]) == ("EX-303", "EX-TG-Shut")
    found = listed(client, q="saucepan")
    assert "hidden" not in str(found)


def test_all_calls_of_the_matches_can_be_frozen(world: World, client: TestClient) -> None:
    catch_up(world)
    first = client.get(LIST, params={"q": "lantern"}).json()
    [card] = first["items"]
    made = client.post(f"{LIST}/freeze", json={"q": "lantern", "marker": first["marker"]})
    assert made.status_code == 200, made.text
    assert made.json()["items"] == card["calls"] == 4
    everything = client.post(f"{LIST}/freeze", json={}).json()["items"]
    assert everything == sum(len(one) for one in groups(world))


def test_one_transmission_at_several_tunings_is_one_call(world: World, client: TestClient) -> None:
    load(world, calls.tuned())
    group(world)
    catch_up(world)
    key = keys(world)
    best = [key[f"ex-tuned-{name}-400.mp3"] for name in ("first", "second")]
    [card] = [card for card in listed(client) if set(members(card)) & set(best)]
    assert members(card) == set(best)
    assert (card["calls"], len(card["speakers"])) == (2, 2)
    found = ask(client, key["ex-tuned-second-900.mp3"])
    assert (found["total"], found["copies"]) == (6, 4)
    assert {call["copy_of"] for call in found["calls"]} == {None, *best}
    joined = [round(call["joined"]["gap"], 2) for call in found["calls"] if call["joined"]]
    assert joined == [2]  # one pause, however many readings there are


def test_other_tunings_can_support_different_words(world: World, client: TestClient) -> None:
    load(world, calls.tuned())
    group(world)
    key = keys(world)
    calls.tuned_words(world.pg, key)
    lead = key["ex-tuned-first-400.mp3"]

    def readings():
        return {c["key"]: c["transcript"] for c in ask(client, lead)["calls"]}

    said = readings()
    assert said[lead]["text"] == "Polish the bell."
    alternative = said[lead]["alternative"]
    assert alternative["text"].casefold().rstrip(".") == "polish the bowl"
    assert (alternative["agreeing"], alternative["tunings"]) == (2, 3)
    fields: Any = SCHEMAS["ConversationCall"]["properties"]
    described = fields["transcript"]["properties"]
    assert set(said[lead]) <= set(described)
    assert set(alternative) == set(described["alternative"]["properties"])
    assert all("alternative" not in v for k, v in said.items() if k != lead)

    # Another model version is not another tuning of the same reading.
    peer = key["ex-tuned-first-900.mp3"]
    world.pg.execute("UPDATE radio.transcript SET version='2' WHERE event_key=%s", (peer,))
    assert "alternative" not in readings()[lead]
    world.pg.execute("UPDATE radio.transcript SET version='1' WHERE event_key=%s", (peer,))

    # A partial clip from another tuning can be a copy without covering this whole turn.
    world.pg.execute(
        "UPDATE radio.call SET audio_seconds=1 WHERE mp3 LIKE '%ex-tuned-first-900.mp3'"
    )
    assert "alternative" not in readings()[lead]


def test_an_alternative_cannot_name_the_leads_file(world: World, client: TestClient) -> None:
    load(world, calls.tuned())
    group(world)
    key = keys(world)
    calls.tuned_words(world.pg, key)
    lead = key["ex-tuned-first-400.mp3"]
    world.pg.execute(
        "UPDATE radio.transcript SET text='play ex-tuned-first-400.mp3' WHERE event_key IN (%s,%s)",
        (key["ex-tuned-first-0.mp3"], key["ex-tuned-first-900.mp3"]),
    )
    first = next(c for c in ask(client, lead)["calls"] if c["key"] == lead)
    assert first["transcript"]["text"] == "Polish the bell."
    assert "alternative" not in first["transcript"]


@pytest.mark.parametrize("legacy", [False, True])
def test_a_long_conversation_is_one_card(world: World, client: TestClient, legacy: bool) -> None:
    load(world, calls.long())
    group(world)
    catch_up(world)
    if legacy:
        world.pg.execute("DROP TABLE radio.dirty_day")
    cards = listed(client, 1)
    assert [members(card) for card in cards] == groups(world)
    assert max(card["calls"] for card in cards) == 450


def test_large_list_regroup_expires_cursor(world: World, client: TestClient) -> None:
    load(world, calls.long())
    group(world)
    catch_up(world)

    def first() -> str:
        return client.get(LIST, params={"limit": 1}).json()["after"]

    def expired(after: str) -> None:
        reply = client.get(LIST, params={"after": after})
        assert reply.status_code == 410 and reply.json()["error"]["code"] == "list_expired"

    before = first()
    change(client, "boundary", "start", keys(world)["ex-lamp-three.mp3"], was=None)
    expired(before)
    before = first()
    world.pg.execute("DELETE FROM radio.conversations WHERE start_utc >= '2025-07-10T22:00:00Z'")
    expired(before)


def test_no_time_to_continue_expires_the_list(world: World) -> None:
    from airsweeper.viewer.db import Database
    from airsweeper.viewer.errors import Problem
    from airsweeper.viewer.query import conversations
    from airsweeper.viewer.query.filter import Filter
    from tests.viewer.test_refresh import on

    async def resume(db: Database) -> None:
        async with db.read() as conn:
            page = await conversations.page(conn, Filter(), limit=1)
            assert page["after"]
            with pytest.raises(Problem) as error:
                await conversations.page(conn, Filter(), page["after"], limit=1, seconds=0)
            assert error.value.status == 410 and error.value.body["error"]["code"] == "list_expired"

    on(world, resume)


def test_the_list_before_the_first_grouping(world: World, client: TestClient) -> None:
    world.pg.execute("DROP TABLE radio.conversation_members,radio.conversations CASCADE")
    catch_up(world)
    cards = listed(client, 2)
    assert {(card["calls"], card["matching"]) for card in cards} == {(1, 1)}
    assert len({card["key"] for card in cards}) == len(cards) == len(keys(world))
    assert client.get(f"{LIST}/count").json()["count"] == len(cards)
    wrong = client.get(LIST, params={"filter": '{"kinds":["message"]}'})
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (400, "bad_filter")


@pytest.mark.parametrize(
    "seconds,short", [(0.02, True), (0.06, True), (0.061, False), (None, True)]
)
def test_short_transcript_in_search_and_call(
    world: World, client: TestClient, seconds: float | None, short: bool
) -> None:
    from airsweeper.viewer.refresh import search_items
    from tests.viewer.test_refresh import on

    three = keys(world)["ex-lamp-three.mp3"]
    catch_up(world)
    assert any(row["text"] == calls.WORDS for row in in_search(client))
    world.pg.execute(
        """UPDATE radio.call c SET audio_seconds=%s FROM radio.event e
           WHERE e.id=c.event_id AND e.event_key=%s""",
        (seconds, three),
    )
    # The event duration decides only when the recording has no audio duration.
    world.pg.execute("UPDATE radio.event SET seconds=0.060 WHERE event_key=%s", (three,))
    on(world, search_items.transcripts)
    reply = client.get("/api/v1/search", params={"q": "lantern"})
    assert reply.status_code == 200
    matches = [item for item in reply.json()["items"] if item["key"] == three]
    assert bool(matches) is not short
    [call] = [row for row in ask(client, three)["calls"] if row["key"] == three]
    expected = "too short to trust" if short else calls.WORDS
    assert call["transcript"]["text"] == expected
    assert call["transcript"]["state"] == ("too_short" if short else "done")
    assert call["audio"] == "stored"
    [row] = [item for item in in_search(client) if item["key"] == three]
    assert row["text"] == expected
    detail = client.get(f"/api/v1/items/{three}").json()
    assert detail["transcripts"][0]["text"] == expected
    assert world.pg.execute(
        "SELECT text FROM radio.transcript WHERE event_key=%s", (three,)
    ).fetchone() == (calls.WORDS,)


def _open_name(world: World, subject: str, label: str) -> None:
    proposal = {
        "name": label,
        "source": "Example notebook",
        "version": "1",
        "for": ["Example reason"],
        "against": ["Example limit"],
        "context_only": False,
    }
    world.pg.execute(
        "INSERT INTO viewer.name_target(subject,uses,frames,tunings) VALUES (%s,10,0,'{}') "
        "ON CONFLICT DO NOTHING",
        (subject,),
    )
    world.pg.execute(
        "INSERT INTO viewer.name_candidate(subject,priority,fingerprint,proposal) "
        "VALUES (%s,0,%s,%s)",
        (subject, f"fingerprint-{subject}", Jsonb(proposal)),
    )


def test_saved_channel_names_and_open_suggestions(world: World, client: TestClient) -> None:
    key = keys(world)
    three, night = key["ex-lamp-three.mp3"], key["ex-night-late.mp3"]
    change(client, "name", "Example Fire", subject="channel:dmr:451000000")
    _open_name(world, "dmr-group::EX-TG-Lamp", "EX Lamps")
    _open_name(world, "channel:nfm:451100000", "Example Night")

    cards = {card["key"]: card for card in listed(client)}
    main = next(card for card in cards.values() if three in {one["key"] for one in card["members"]})
    assert main["channel_name"] == "Example Fire"
    assert main["suggestion"]["label"] == "EX Lamps"
    assert main["suggestion"]["subject"] == "dmr-group::EX-TG-Lamp"
    assert main["suggestion"]["confidence"] == "name"
    dark = next(card for card in cards.values() if night in {one["key"] for one in card["members"]})
    assert dark["channel_name"] is None
    assert dark["suggestion"]["label"] == "Example Night"
    assert dark["suggestion"]["subject"] == "channel:nfm:451100000"

    rows = {row["key"]: row for row in in_search(client)}
    assert rows[three]["channel_name"] == "Example Fire"
    assert rows[three]["suggestion"]["label"] == "EX Lamps"
    assert rows[night]["suggestion"]["label"] == "Example Night"

    detail = ask(client, three)
    assert detail["channel_name"] == "Example Fire"
    assert detail["suggestion"]["label"] == "EX Lamps"
    [call] = [call for call in detail["calls"] if call["key"] == three]
    assert call["channel_name"] == "Example Fire"
    assert call["suggestion"]["subject"] == "dmr-group::EX-TG-Lamp"


def test_scoped_talkgroup_matches_unscoped_suggestion(world: World, client: TestClient) -> None:
    key = keys(world)["ex-lamp-one.mp3"]
    unscoped = f"dmr-group::{calls.GROUP}"
    _open_name(world, unscoped, "EX Lamps")
    detail = ask(client, key)
    [call] = [call for call in detail["calls"] if call["key"] == key]
    scoped = call["to"]["id"]
    assert scoped == "dmr-group:cc%3A3%40451000000:EX-TG-Lamp"

    def match() -> dict[str, dict[str, Any]]:
        found = client.get("/api/v1/edits/suggestions", params={"match": [scoped]}).json()
        return {row["subject"]: row for row in found["suggestions"]}

    assert match()[unscoped]["possible"] == "EX Lamps"
    change(client, "name", "Scoped lamps", subject=scoped)
    assert match() == {}
    change(client, "name", None, subject=scoped, was="Scoped lamps")
    assert match()[unscoped]["possible"] == "EX Lamps"
    change(client, "name", "Group lamps", subject=unscoped)
    assert match()[unscoped]["name"] == "Group lamps"
    assert match()[unscoped]["possible"] is None


def test_channel_names_follow_protocol_aliases(world: World, client: TestClient) -> None:
    made = Recording("ex-aliases", "EX-Receiver-1", calls.SIX, 452_000_000)
    for mode, channel, second, source, talkgroup, name in (
        ("nxdn48", 0, 10, "EX-ND1", "EX-NG1", "ex-nd1.mp3"),
        ("p25p2", 1, 30, "EX-PD1", "EX-PG1", "ex-pd1.mp3"),
        ("nxdn96", 2, 50, "EX-ND2", "EX-NG2", "ex-nd2.mp3"),
    ):
        made.add(
            "calls",
            mode,
            second,
            channel,
            slot=1,
            code="CC 1",
            talkgroup=talkgroup,
            group=True,
            source=source,
            seconds=4,
            status="audio",
            file=name,
        )
    load(world, made)
    group(world)
    catch_up(world)
    found = keys(world)
    nd, pd, legacy = found["ex-nd1.mp3"], found["ex-pd1.mp3"], found["ex-nd2.mp3"]
    change(client, "name", "Example NXDN", subject="channel:nxdn:452000000")
    change(client, "name", "Example P25", subject="channel:p25:452012500")
    change(client, "name", "Example Legacy NXDN", subject="channel:nxdn96:452025000")
    expected = {nd: "Example NXDN", pd: "Example P25", legacy: "Example Legacy NXDN"}

    search = {row["key"]: row for row in in_search(client)}
    for key, label in expected.items():
        assert search[key]["channel_name"] == label

    cards = listed(client)
    for key, label in expected.items():
        card = next(one for one in cards if key in {member["key"] for member in one["members"]})
        assert card["channel_name"] == label

    for key, label in expected.items():
        detail = ask(client, key)
        assert detail["channel_name"] == label
        [row] = [call for call in detail["calls"] if call["key"] == key]
        assert row["channel_name"] == label

    reply = client.get("/api/v1/trunked/items", params={"view": "timeline"})
    assert reply.status_code == 200, reply.text
    timeline = {row["key"]: row for row in reply.json()["items"]}
    for key, label in expected.items():
        assert timeline[key]["channel_name"] == label

    reply = client.get("/api/v1/trunked/summary", params={"view": "channels"})
    assert reply.status_code == 200, reply.text
    summary = {(row["freq_hz"], row["system"]): row for row in reply.json()["rows"]}
    assert summary[452_000_000, "NXDN"]["protocol"] == "nxdn"
    assert summary[452_000_000, "NXDN"]["channel_name"] == "Example NXDN"
    assert summary[452_012_500, "P25"]["protocol"] == "p25"
    assert summary[452_012_500, "P25"]["channel_name"] == "Example P25"
    assert summary[452_025_000, "NXDN"]["channel_name"] == "Example Legacy NXDN"


def test_channel_name_edits_reconcile_protocol_aliases(world: World, client: TestClient) -> None:
    made = Recording("ex-alias-names", "EX-Receiver-1", calls.SIX, 452_000_000)
    for mode, channel, second, source, talkgroup, name in (
        ("nxdn96", 2, 10, "EX-ND1", "EX-NG1", "ex-nd1.mp3"),
        ("nxdn96", 3, 30, "EX-ND2", "EX-NG2", "ex-nd2.mp3"),
    ):
        made.add(
            "calls",
            mode,
            second,
            channel,
            slot=1,
            code="CC 1",
            talkgroup=talkgroup,
            group=True,
            source=source,
            seconds=4,
            status="audio",
            file=name,
        )
    load(world, made)
    group(world)
    catch_up(world)
    found = keys(world)
    main, other = found["ex-nd1.mp3"], found["ex-nd2.mp3"]
    alias = "channel:nxdn96:452025000"
    canonical = "channel:nxdn:452025000"
    untouched = "channel:nxdn96:452037500"

    def names() -> list[tuple[str, str]]:
        return world.pg.execute(
            "SELECT identity,name FROM viewer.name WHERE identity LIKE 'channel:%' ORDER BY identity"
        ).fetchall()

    def shown(key: str) -> tuple[str | None, str | None, str | None]:
        search = {row["key"]: row for row in in_search(client)}[key]["channel_name"]
        detail = ask(client, key)
        timeline = {
            row["key"]: row
            for row in client.get("/api/v1/trunked/items", params={"view": "timeline"}).json()[
                "items"
            ]
        }
        return search, detail["channel_name"], timeline[key]["channel_name"]

    change(client, "name", "Example Legacy NXDN", subject=alias)
    assert [
        (row["id"], row["name"])
        for row in client.get("/api/v1/edits/names").json()["names"]
        if row["id"].startswith("channel:")
    ] == [(canonical, "Example Legacy NXDN")]
    change(client, "name", "Example Other", subject=untouched)
    adopted = change(
        client, "name", "Example Canonical NXDN", subject=canonical, was="Example Legacy NXDN"
    )
    assert names() == [
        (canonical, "Example Canonical NXDN"),
        (untouched, "Example Other"),
    ]
    assert shown(main) == ("Example Canonical NXDN",) * 3
    assert shown(other) == ("Example Other",) * 3

    def undo(made: dict[str, Any]) -> None:
        reply = client.post(f"/api/v1/changes/{made['id']}/undo", json={})
        assert reply.status_code == 200, reply.text

    def redo(made: dict[str, Any]) -> None:
        reply = client.post(f"/api/v1/changes/{made['id']}/redo", json={})
        assert reply.status_code == 200, reply.text

    undo(adopted)
    assert names() == [
        (canonical, "Example Legacy NXDN"),
        (untouched, "Example Other"),
    ]
    assert shown(main) == ("Example Legacy NXDN",) * 3
    redo(adopted)
    assert names() == [
        (canonical, "Example Canonical NXDN"),
        (untouched, "Example Other"),
    ]

    cleared = change(client, "name", None, subject=canonical, was="Example Canonical NXDN")
    assert names() == [(untouched, "Example Other")]
    assert shown(main) == (None, None, None)
    assert shown(other) == ("Example Other",) * 3
    undo(cleared)
    assert names() == [
        (canonical, "Example Canonical NXDN"),
        (untouched, "Example Other"),
    ]
    assert shown(main) == ("Example Canonical NXDN",) * 3
    redo(cleared)
    assert names() == [(untouched, "Example Other")]
    assert shown(main) == (None, None, None)


def test_channel_name_undo_respects_protocol_aliases(world: World, client: TestClient) -> None:
    made = Recording("ex-alias-undo", "EX-Receiver-1", calls.SIX, 452_000_000)
    made.add(
        "calls",
        "nxdn96",
        10,
        2,
        slot=1,
        code="CC 1",
        talkgroup="EX-NG1",
        group=True,
        source="EX-ND1",
        seconds=4,
        status="audio",
        file="ex-nd1.mp3",
    )
    load(world, made)
    group(world)
    catch_up(world)
    key = keys(world)["ex-nd1.mp3"]
    alias = "channel:nxdn96:452025000"
    canonical = "channel:nxdn:452025000"

    def names() -> list[tuple[str, str]]:
        return world.pg.execute(
            "SELECT identity,name FROM viewer.name WHERE identity LIKE 'channel:%' ORDER BY identity"
        ).fetchall()

    def shown() -> str | None:
        return {row["key"]: row for row in in_search(client)}[key]["channel_name"]

    def turn(made: dict[str, Any], action: str) -> dict[str, Any]:
        reply = client.post(f"/api/v1/changes/{made['id']}/{action}", json={})
        assert reply.status_code == 200, reply.text
        return reply.json()

    change(client, "name", "Example Legacy", subject=alias)
    cleared = change(client, "name", None, subject=alias, was="Example Legacy")
    newer = change(client, "name", "Example Newer", subject=canonical)
    assert names() == [(canonical, "Example Newer")]
    held = turn(cleared, "undo")
    assert held["retry"] is True and held["counts"]["held"] == 1
    assert names() == [(canonical, "Example Newer")]
    assert shown() == "Example Newer"

    turn(newer, "undo")
    assert names() == []
    restored = turn(cleared, "undo")
    assert restored["summary"] == "1 of 1 undone"
    assert names() == [(canonical, "Example Legacy")]
    assert shown() == "Example Legacy"
    turn(cleared, "redo")
    assert names() == []
    turn(newer, "redo")
    assert names() == [(canonical, "Example Newer")]
    assert shown() == "Example Newer"

    cleared_canonical = change(client, "name", None, subject=canonical, was="Example Newer")
    assert names() == []
    turn(cleared_canonical, "undo")
    assert names() == [(canonical, "Example Newer")]
    assert shown() == "Example Newer"
    turn(cleared_canonical, "redo")
    assert names() == []
    turn(cleared_canonical, "undo")
    assert names() == [(canonical, "Example Newer")]
    assert shown() == "Example Newer"


def test_channel_name_guard_uses_logical_alias_slot(world: World, client: TestClient) -> None:
    made = Recording("ex-alias-guard", "EX-Receiver-1", calls.SIX, 452_000_000)
    made.add(
        "calls",
        "nxdn96",
        10,
        2,
        slot=1,
        code="CC 1",
        talkgroup="EX-NG1",
        group=True,
        source="EX-ND1",
        seconds=4,
        status="audio",
        file="ex-nd1.mp3",
    )
    load(world, made)
    group(world)
    catch_up(world)
    key = keys(world)["ex-nd1.mp3"]
    alias = "channel:nxdn96:452025000"
    canonical = "channel:nxdn:452025000"

    def names() -> list[tuple[str, str]]:
        return world.pg.execute(
            "SELECT identity,name FROM viewer.name WHERE identity LIKE 'channel:%' ORDER BY identity"
        ).fetchall()

    def shown() -> str | None:
        return {row["key"]: row for row in in_search(client)}[key]["channel_name"]

    world.run(
        lambda conn: store.save(conn, store.Edit("name", "Other Window", alias), [None], None)
    )
    assert names() == [(alias, "Other Window")]
    stale = change(client, "name", "Mine", subject=canonical, was=None, status=409)["error"]
    assert (stale["code"], stale["current"]) == ("changed_meanwhile", "Other Window")
    assert names() == [(alias, "Other Window")]
    assert shown() == "Other Window"
    assert [
        (row["id"], row["name"])
        for row in client.get("/api/v1/edits/names").json()["names"]
        if row["id"].startswith("channel:")
    ] == [(canonical, "Other Window")]

    change(client, "name", "Adopted", subject=canonical, was="Other Window")
    assert names() == [(canonical, "Adopted")]
    assert shown() == "Adopted"

    change(client, "name", None, subject=canonical, was="Adopted")
    assert names() == []
    world.run(lambda conn: store.save(conn, store.Edit("name", "Alias Owner", alias), [None], None))
    _open_name(world, canonical, "Suggested")
    candidate = world.pg.execute(
        "SELECT id::text FROM viewer.name_candidate WHERE subject=%s", (canonical,)
    ).fetchone()[0]
    reply = client.post(f"/api/v1/edits/suggestions/{candidate}", json={"action": "accept"})
    assert reply.status_code == 409, reply.text
    assert reply.json()["error"]["code"] == "changed_meanwhile"
    assert names() == [(alias, "Alias Owner")]
    assert shown() == "Alias Owner"


def test_channel_name_suppresses_suggestions_for_protocol_aliases(
    world: World, client: TestClient
) -> None:
    made = Recording("ex-alias-suggest", "EX-Receiver-1", calls.SIX, 452_000_000)
    made.add(
        "calls",
        "nxdn96",
        10,
        2,
        slot=1,
        code="CC 1",
        talkgroup="EX-NG1",
        group=True,
        source="EX-ND1",
        seconds=4,
        status="audio",
        file="ex-nd1.mp3",
    )
    load(world, made)
    group(world)
    catch_up(world)
    key = keys(world)["ex-nd1.mp3"]
    alias = "channel:nxdn96:452025000"
    canonical = "channel:nxdn:452025000"
    detail = ask(client, key)
    [call] = [row for row in detail["calls"] if row["key"] == key]
    talkgroup = call["to"]["id"]
    assert talkgroup.endswith("-group::EX-NG1")
    _open_name(world, alias, "Example Channel Suggestion")
    _open_name(world, talkgroup, "EX Group Suggestion")

    def calls_suggestion() -> tuple[dict[str, Any], dict[str, Any]]:
        found = ask(client, key)
        [row] = [one for one in found["calls"] if one["key"] == key]
        return found["suggestion"], row["suggestion"]

    def search_row() -> dict[str, Any]:
        return {row["key"]: row for row in in_search(client)}[key]

    def timeline_row() -> dict[str, Any]:
        items = client.get("/api/v1/trunked/items", params={"view": "timeline"}).json()["items"]
        return {row["key"]: row for row in items}[key]

    def channel_summary_row() -> dict[str, Any]:
        rows = client.get("/api/v1/trunked/summary", params={"view": "channels"}).json()["rows"]
        return next(row for row in rows if row["freq_hz"] == 452_025_000)

    def inline() -> dict[str, dict[str, Any]]:
        rows = client.get("/api/v1/edits/suggestions", params={"match": [alias, talkgroup]}).json()[
            "suggestions"
        ]
        return {row["subject"]: row for row in rows}

    header, call_suggestion = calls_suggestion()
    assert (header["subject"], call_suggestion["subject"]) == (alias, alias)
    assert search_row()["suggestion"]["subject"] == alias
    assert timeline_row()["suggestion"]["subject"] == alias
    assert channel_summary_row()["suggestion"]["subject"] == alias
    before = inline()
    assert before[alias]["possible"] == "Example Channel Suggestion"
    assert before[talkgroup]["possible"] == "EX Group Suggestion"
    assert client.get("/api/v1/edits/suggestions/overview").json()["open_count"] == 2

    change(client, "name", "Example Saved", subject=canonical)
    header, call_suggestion = calls_suggestion()
    assert ask(client, key)["channel_name"] == "Example Saved"
    assert (header["subject"], call_suggestion["subject"]) == (talkgroup, talkgroup)
    assert header["label"] == call_suggestion["label"] == "EX Group Suggestion"
    assert search_row()["channel_name"] == "Example Saved"
    assert search_row()["suggestion"]["subject"] == talkgroup
    assert timeline_row()["channel_name"] == "Example Saved"
    assert timeline_row()["suggestion"]["subject"] == talkgroup
    assert channel_summary_row()["channel_name"] == "Example Saved"
    assert "suggestion" not in channel_summary_row()
    after = inline()
    assert after[alias]["name"] == "Example Saved"
    assert after[alias]["possible"] is None and after[alias]["count"] == 0
    assert after[talkgroup]["possible"] == "EX Group Suggestion"
    assert (
        client.get("/api/v1/edits/suggestions", params={"subject": alias, "review": "yes"}).json()[
            "suggestions"
        ]
        == []
    )
    assert client.get("/api/v1/edits/suggestions/overview").json()["open_count"] == 1
    queue = client.get("/api/v1/edits/suggestions").json()["suggestions"]
    assert [row["subject"] for row in queue] == [talkgroup]

    change(client, "name", None, subject=canonical, was="Example Saved")
    header, call_suggestion = calls_suggestion()
    assert (header["subject"], call_suggestion["subject"]) == (alias, alias)
    assert header["label"] == "Example Channel Suggestion"
    assert search_row()["suggestion"]["subject"] == alias
    assert timeline_row()["suggestion"]["subject"] == alias
    assert channel_summary_row()["suggestion"]["subject"] == alias
    restored = inline()
    assert restored[alias]["possible"] == "Example Channel Suggestion"
    assert restored[alias]["count"] == 1
    assert client.get("/api/v1/edits/suggestions", params={"subject": alias}).json()["suggestions"][
        0
    ]["candidates"]
    assert client.get("/api/v1/edits/suggestions/overview").json()["open_count"] == 2
    queue = client.get("/api/v1/edits/suggestions").json()["suggestions"]
    assert {row["subject"] for row in queue} == {alias, talkgroup}


def test_channel_directory_returns_observed_tunings(world: World, client: TestClient) -> None:
    made = Recording("ex-tunings", "EX-Receiver-1", calls.SIX, 452_000_000)
    made.add("calls", "dmr", 1, frequency_hz=452_000_000, seconds=1, status="ok")
    for second in (2, 3, 4):
        made.add("calls", "nxdn", second, frequency_hz=452_001_000, seconds=1, status="ok")
    made.add("calls", "dmr", 5, frequency_hz=452_010_000, seconds=1, status="ok")
    load(world, made)
    catch_up(world)
    mixed = client.get(
        "/api/v1/summary/channels",
        params={"low": 452_000_000, "high": 452_002_000, "raster": 12500},
    )
    assert mixed.status_code == 200, mixed.text
    [row] = mixed.json()["channels"]
    assert row["freq_hz"] == 452_000_000
    assert row["tunings"] == [
        {"freq_hz": 452_001_000, "type": "nxdn", "events": 3},
        {"freq_hz": 452_000_000, "type": "dmr", "events": 1},
    ]
    single = client.get(
        "/api/v1/summary/channels",
        params={"low": 452_010_000, "high": 452_010_001, "raster": 0},
    )
    assert single.status_code == 200, single.text
    [one] = single.json()["channels"]
    assert one["tunings"] == [{"freq_hz": 452_010_000, "type": "dmr", "events": 1}]


def test_scoped_talkgroup_name_search_in_choices(world: World, client: TestClient) -> None:
    made = Recording("ex-scoped-choice", "EX-Receiver-1", calls.SIX, 451_000_000)
    for second in (10, 20):
        made.add(
            "calls",
            "dmr",
            second,
            4,
            seconds=2,
            status="ok",
            decoded={
                "type": "call",
                "talkgroup": "EX-TG-Scoped",
                "source": "EX-401",
                "group": True,
                "system": 72,
                "colour": 4,
            },
        )  # fmt: skip
    load(world, made)
    catch_up(world)
    scoped = "dmr-group:sys%3A72:EX-TG-Scoped"
    change(client, "name", "Scoped lamps", subject=scoped)
    path = "/api/v1/calls/choices"
    reply = client.get(path, params={"talkgroup": "Scoped lamps"})
    assert reply.status_code == 200, reply.text
    assert [(one["id"], one["name"], one["calls"]) for one in reply.json()["talkgroups"]] == [
        (scoped, "Scoped lamps", 2)
    ]
    every = client.get(path).json()["talkgroups"]
    assert [(one["name"], one["calls"]) for one in every if one["id"] == scoped] == [
        ("Scoped lamps", 2)
    ]


def test_choice_name_fallback_skips_network_with_exact_scoped_name(
    world: World, client: TestClient
) -> None:
    made = Recording("ex-choice-override", "EX-Receiver-1", calls.SIX, 451_000_000)
    for second, system, source in ((10, 72, "EX-401"), (20, 73, "EX-402")):
        made.add(
            "calls",
            "dmr",
            second,
            4,
            seconds=2,
            status="ok",
            decoded={
                "type": "call",
                "talkgroup": "EX-TG-Dispatch",
                "source": source,
                "group": True,
                "system": system,
                "colour": 4,
            },
        )  # fmt: skip
    load(world, made)
    catch_up(world)
    north = "dmr-group:sys%3A72:EX-TG-Dispatch"
    south = "dmr-group:sys%3A73:EX-TG-Dispatch"
    change(client, "name", "Dispatch", subject="dmr-group::EX-TG-Dispatch")
    change(client, "name", "Maintenance", subject=north)
    path = "/api/v1/calls/choices"
    fallback = client.get(path, params={"talkgroup": "Dispatch"})
    assert fallback.status_code == 200, fallback.text
    assert [
        (one["id"], one["name"], one["stored"], one["calls"])
        for one in fallback.json()["talkgroups"]
    ] == [(south, "Dispatch", None, 1)]
    exact = client.get(path, params={"talkgroup": "Maintenance"})
    assert exact.status_code == 200, exact.text
    assert [(one["id"], one["name"], one["stored"]) for one in exact.json()["talkgroups"]] == [
        (north, "Maintenance", "Maintenance")
    ]


def test_scoped_name_closure_keeps_other_network_suggestion(world: World) -> None:
    made = Recording("ex-scoped-suggest", "EX-Receiver-1", calls.SIX, 451_000_000)
    for second, system, source, name in (
        (10, 72, "EX-411", "north"),
        (20, 73, "EX-412", "south"),
    ):
        made.add(
            "calls",
            "dmr",
            second,
            4,
            seconds=2,
            status="ok",
            file=f"ex-scoped-suggest-{name}.mp3",
            decoded={
                "type": "call",
                "talkgroup": "EX-TG-Suggest",
                "source": source,
                "group": True,
                "system": system,
                "colour": 4,
            },
        )
    load(world, made)
    catch_up(world)
    client = world.browser()
    north = "dmr-group:sys%3A72:EX-TG-Suggest"
    south = "dmr-group:sys%3A73:EX-TG-Suggest"
    _open_name(world, north, "EX North Suggestion")
    _open_name(world, south, "EX South Suggestion")
    found = keys(world)
    north_key = found["ex-scoped-suggest-north.mp3"]
    south_key = found["ex-scoped-suggest-south.mp3"]

    def suggestions() -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        rows = {row["key"]: row for row in in_search(client)}
        return rows[north_key].get("suggestion"), rows[south_key].get("suggestion")

    north_suggestion, south_suggestion = suggestions()
    assert north_suggestion is not None and north_suggestion["label"] == "EX North Suggestion"
    assert south_suggestion is not None and south_suggestion["label"] == "EX South Suggestion"
    change(client, "name", "North", subject=north)
    north_suggestion, south_suggestion = suggestions()
    assert north_suggestion is None
    assert south_suggestion is not None and south_suggestion["subject"] == south
    assert south_suggestion["label"] == "EX South Suggestion"
    change(client, "name", None, subject=north, was="North")
    change(client, "name", "EX Shared", subject="dmr-group::EX-TG-Suggest")
    assert suggestions() == (None, None)
