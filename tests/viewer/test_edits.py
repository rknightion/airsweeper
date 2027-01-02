"""Edits against a disposable database, mostly through HTTP. All rows are invented."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from airsweeper import cli, listen_search, listen_store
from airsweeper.config import load
from airsweeper.harvest import leases, replica
from airsweeper.viewer import create_app
from airsweeper.viewer.db import Database
from airsweeper.viewer.edits import items, store
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.settings import Settings, resolve

pytest_plugins = ["tests.test_listen_search"]

NAME = "sensor::EX-101"

# The event view has no heap. Count frame leaves, hot events, frame anchors
# and facts retained after a partition was archived.
EVENT_READS = """SELECT sum(seq_tup_read+idx_tup_fetch)::bigint
    FROM pg_stat_xact_user_tables
    WHERE relid IN ('radio.hot_event'::regclass,'radio.archived_fact'::regclass)
       OR relid IN (SELECT relid FROM pg_partition_tree('radio.frame') WHERE isleaf)"""


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass
class World:
    """A search copy with invented messages, the two roles of the viewer, and its settings."""

    pg: Any
    folder: Path
    config: Path
    settings: Settings
    clients: list[TestClient] = field(default_factory=list)

    def build(self) -> None:
        self.pg.execute(leases.SCHEMA, prepare=False)
        replica.initialise(self.pg)
        self.pg.execute(
            """GRANT USAGE ON SCHEMA radio TO example_read,example_edit;
            GRANT SELECT ON ALL TABLES IN SCHEMA radio TO example_read,example_edit"""
        )

    def load(self, name: str, *rows: tuple[str, float], version: str = "1") -> dict[str, str]:
        """Load or replace one recording. A row is a text and its second. Return key by text."""
        path = self.folder / f"{name}-{version}.db"
        with listen_store.run(path, {}) as (db, run):
            found = [
                (
                    "messages",
                    {
                        "mode": "example",
                        "utc": f"2025-01-01T10:00:{second:09.6f}Z",
                        "frequency_hz": 100000,
                        "sample_offset": round(second * 1000),
                        "passed": True,
                        "check": "test",
                        "decoded": {"text": text},
                    },
                )
                for text, second in rows
            ]
            listen_store.insert(db, run, self.folder, found, {"path": name, "uid": digest(name)})
        listen_search.sync(
            self.pg,
            path,
            owner=digest("owner " + name),
            part="events",
            digest=digest(name + version),
        )
        return {text: key for text, key, _ in self.texts() if text in dict(rows)}

    def texts(self) -> list[tuple[str, str, str]]:
        return self.pg.execute(
            """SELECT d.text,e.event_key,r.uid::text FROM radio.event e
            JOIN radio.document d ON d.event_id=e.id JOIN radio.recording r ON r.id=e.recording_id
            ORDER BY d.text"""
        ).fetchall()

    def browser(self) -> TestClient:
        headers = {"origin": "http://localhost", "content-type": "application/json"}
        client = TestClient(create_app(self.settings), "http://localhost", headers=headers)
        client.__enter__()
        self.clients.append(client)
        return client

    def run(self, work: Callable) -> Any:
        """Call something that the viewer's later pages will call, on its edit connection."""

        async def go() -> Any:
            db = Database(self.settings.read_dsn, self.settings.edit_dsn)
            await db.open()
            try:
                async with db.edit() as conn:
                    return await work(conn)
            finally:
                await db.close()

        return asyncio.run(go())

    def edits(self) -> list[tuple]:
        """Every current edit with the text of the item that its key leads to."""
        return self.pg.execute(
            """SELECT e.kind,coalesce(t.name,e.subject),e.value,d.text FROM viewer.edit e
            LEFT JOIN viewer.item i ON i.id=e.item LEFT JOIN viewer.tag t ON t.id::text=e.subject
            LEFT JOIN radio.recording r ON r.uid=i.recording
            LEFT JOIN radio.event v ON v.event_key=i.key AND v.recording_id=r.id
            LEFT JOIN radio.document d ON d.event_id=v.id ORDER BY 1,2,4"""
        ).fetchall()

    def tagged(self, name: str) -> list[str]:
        return [row[3] for row in self.edits() if row[:2] == ("tag", name)]


@pytest.fixture
def world(postgres, tmp_path: Path) -> Iterator[World]:
    pg, dsn = postgres
    pg.execute("CREATE ROLE example_read LOGIN; CREATE ROLE example_edit LOGIN")
    pg.execute("GRANT CREATE ON DATABASE one_test TO example_edit")
    for name in ("read", "edit"):
        path = tmp_path / f"{name}.dsn"
        path.write_text(dsn.read_text().replace("user=postgres", f"user=example_{name}"))
        path.chmod(0o600)
    config = tmp_path / "viewer.toml"
    config.write_text("[viewer]\nread_dsn_file='read.dsn'\nedit_dsn_file='edit.dsn'\n")
    made = World(pg, tmp_path, config, resolve(load(config).viewer, tmp_path))
    made.build()
    assert cli.main(["viewer", "migrate", "--config", str(config)]) == cli.OK
    yield made
    for client in made.clients:
        client.__exit__(None, None, None)


def change(client: TestClient, kind: str, value: Any, *keys: str, status: int = 200, **more) -> Any:
    body = {"kind": kind, "value": value, "items": [{"key": key} for key in keys], **more}
    reply = client.post("/api/v1/changes", json=body)
    assert reply.status_code == status, reply.text
    return reply.json()


def nine(world: World) -> list[str]:
    keys = world.load("nine", *((f"invented {n}", n) for n in range(9)))
    return [keys[f"invented {n}"] for n in range(9)]


def test_migrate_twice(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.pg.execute("DROP SCHEMA viewer CASCADE")
    assert cli.main(["viewer", "migrate", "--config", str(world.config)]) == cli.OK
    assert (
        capsys.readouterr().out
        == "added 0004_edits, 0030_runs, 0038_choices, 0043_follow, 0065_alerts, 0066_suggestions, 0067_listening, 0068_catalogue, 0070_alert-calls, 0080_idempotency, 0083_alert-delivery, 0084_viewer-entities, 0091_edit-search, 0092_conversation-boundaries, 0112_scoped-party-names\n"
    )
    one = nine(world)[0]
    change(world.browser(), "note", "hello", one)
    assert cli.main(["viewer", "migrate", "--config", str(world.config)]) == cli.OK
    assert capsys.readouterr().out == "the viewer's tables are up to date\n"
    assert world.edits() == [("note", "", "hello", "invented 0")]
    foreign = world.pg.execute(
        """SELECT count(*),count(*) FILTER (WHERE confrelid::regclass::text NOT LIKE 'viewer.%')
        FROM pg_constraint WHERE contype='f' AND connamespace='viewer'::regnamespace"""
    ).fetchone()
    assert foreign[0] > 0 and foreign[1] == 0


def test_without_tables_or_edit_connection(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.pg.execute("DROP SCHEMA viewer CASCADE")
    reply = world.browser().get("/api/v1/changes")
    assert (reply.status_code, reply.json()["error"]["code"]) == (503, "not_migrated")
    world.config.write_text("[viewer]\nread_dsn_file='read.dsn'\n")
    assert cli.main(["viewer", "migrate", "--config", str(world.config)]) == cli.USAGE
    assert "edit_dsn_file" in capsys.readouterr().err


def test_a_rebuild_keeps_every_edit(world: World) -> None:
    keys = nine(world)
    other = world.load("other", ("invented other", 30))["invented other"]
    client = world.browser()
    change(client, "tag", True, keys[2], other, tag="Wrong")
    change(client, "note", "look here", other)
    change(client, "favourite", True, keys[3])
    change(client, "correction", "INVENTED 4", keys[4], subject="text")
    change(client, "name", "Example meter", subject=NAME)
    before = world.edits()
    assert before == [
        ("correction", "text", "INVENTED 4", "invented 4"),
        ("favourite", "", True, "invented 3"),
        ("name", NAME, "Example meter", None),
        ("note", "", "look here", "invented other"),
        ("tag", "Wrong", True, "invented 2"),
        ("tag", "Wrong", True, "invented other"),
    ]
    history = client.get("/api/v1/changes").json()
    old = world.pg.execute("SELECT min(id) FROM radio.event WHERE event_key=%s", (other,))
    old_number = old.fetchone()

    world.pg.execute("DROP SCHEMA radio CASCADE; CREATE SCHEMA radio")
    world.build()
    world.run(items.relink)  # an empty copy must not put anything in doubt
    world.load("other", ("invented other", 30))
    world.run(items.relink)
    nine(world)
    world.run(items.relink)

    new = world.pg.execute("SELECT min(id) FROM radio.event WHERE event_key=%s", (other,))
    assert new.fetchone() != old_number
    assert world.edits() == before
    assert world.run(items.look) == []
    assert client.get("/api/v1/changes").json() == history
    views = {
        name: world.pg.execute(f"SELECT count(*) FROM viewer.{name}").fetchone()[0]
        for name in ("item_tag", "note", "favourite", "name", "correction")
    }
    assert views == {"item_tag": 2, "note": 1, "favourite": 1, "name": 1, "correction": 1}


def test_the_original_never_changes(world: World) -> None:
    keys = nine(world)

    def copy() -> list[tuple]:
        return [
            world.pg.execute(
                f"SELECT count(*),md5(string_agg(x::text,'|' ORDER BY x::text)) FROM radio.{name} x"
            ).fetchone()
            for name in ("event", "document", "recording", "party", "event_party")
        ]

    before = copy()
    client = world.browser()
    made = change(client, "correction", {"text": ["corrected"]}, *keys, subject="fields")
    change(client, "tag", True, *keys, tag="wrong")
    assert client.post(f"/api/v1/changes/{made['id']}/undo", json={}).status_code == 200
    assert client.post(f"/api/v1/changes/{made['id']}/redo", json={}).status_code == 200
    change(client, "tag", None, *keys, tag="wrong")
    world.run(items.relink)
    assert copy() == before

    denied = pytest.importorskip("psycopg").errors.InsufficientPrivilege
    with pytest.raises(denied):
        world.run(lambda conn: conn.execute("UPDATE radio.event SET freq_hz=1"))


def test_two_browsers_edit_one_note(world: World) -> None:
    key = nine(world)[0]
    one, two = world.browser(), world.browser()
    change(one, "note", "first", key)
    change(one, "note", "from one", key, was="first")
    refused = change(two, "note", "from two", key, was="first", status=409)["error"]
    assert (refused["code"], refused["yours"], refused["current"]) == (
        "changed_meanwhile",
        "from two",
        "from one",
    )
    assert world.edits() == [("note", "", "from one", "invented 0")]
    # A browser that never saw the note cannot replace it either.
    assert change(two, "note", "blind", key, status=409)["error"]["current"] == "from one"
    change(two, "note", "both", key, was="from one")
    # Nor can one that still shows a note which is gone.
    change(one, "note", "  ", key, was="both")
    assert world.edits() == []
    assert change(two, "note", "late", key, was="both", status=409)["error"]["current"] is None
    change(one, "name", "Meter", subject=NAME)
    assert change(two, "name", "Other", subject=NAME, status=409)["error"]["current"] == "Meter"


def test_history(world: World) -> None:
    keys = nine(world)
    one, two = world.browser(), world.browser()
    for number in range(125):
        change(one, "note", f"note {number}", keys[0], was=f"note {number - 1}" if number else None)
    seen, after = [], ""
    while after is not None:
        page = two.get("/api/v1/changes", params={"limit": 50, "after": after}).json()
        seen += page["changes"]
        after = page["after"]
    assert [row["edit"]["value"] for row in seen] == [f"note {n}" for n in range(124, -1, -1)]
    shown = two.get(f"/api/v1/changes/{seen[0]['id']}").json()
    assert shown == one.get(f"/api/v1/changes/{seen[0]['id']}").json()
    assert shown["at"].endswith("Z") and shown["source"] == "hand"
    [row] = shown["changes"]
    assert (row["before"], row["after"], row["result"]) == ("note 123", "note 124", "done")
    assert (row["item"]["key"], row["item"]["t"]) == (keys[0], "2025-01-01T10:00:00.000000Z")


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"kind": "example", "value": True}, "bad_kind"),
        ({"kind": "tag", "tag": "a", "value": 1}, "bad_value"),
        ({"kind": "tag", "tag": " ", "value": True}, "bad_subject"),
        ({"kind": "tag", "tag": "é" * 120 + "📻", "value": True}, "bad_subject"),
        ({"kind": "note", "value": "a\0b"}, "bad_value"),
        ({"kind": "correction", "subject": "text", "value": "a\0b"}, "bad_value"),
        ({"kind": "correction", "value": "a"}, "bad_subject"),
        ({"kind": "name", "subject": "EX-101", "value": "a"}, "bad_identity"),
        ({"kind": "note"}, "bad_value"),
        ({"kind": "note", "value": "a", "items": []}, "bad_items"),
        ({"kind": "note", "value": "a", "items": [{"key": "f" * 64}]}, "no_item"),
    ],
)
def test_refused_changes(world: World, body: dict, code: str) -> None:
    body = {"items": [{"key": nine(world)[0]}]} | body
    reply = world.browser().post("/api/v1/changes", json=body)
    assert 400 <= reply.status_code < 500
    assert reply.json()["error"]["code"] == code
    assert world.edits() == []
    assert world.pg.execute("SELECT count(*) FROM viewer.change_set").fetchone() == (0,)


def test_reprocessing(world: World) -> None:
    rows = [
        ("clear", 1),
        ("gone", 5),
        ("split", 10),
        ("crowd a", 20),
        ("crowd b", 20.1),
        ("same", 30),
    ]
    keys = world.load("again", *rows)
    client = world.browser()
    for text in ("clear", "gone", "split", "crowd a", "same"):
        change(client, "note", f"on {text}", keys[text])
    change(client, "tag", True, keys["clear"], tag="keep")
    recording = client.get("/api/v1/changes").json()["changes"][0]["id"]
    recording = client.get(f"/api/v1/changes/{recording}").json()["changes"][0]["item"]["recording"]

    moved = world.load(
        "again",
        *[("clear", 1.05), ("split", 9.9), ("split two", 10.1), ("crowd b", 20.1), ("same", 30)],
        version="2",
    )
    assert moved["clear"] != keys["clear"] and moved["same"] == keys["same"]
    world.run(items.relink)
    assert ("note", "", "on clear", "clear") in world.edits()
    assert world.tagged("keep") == ["clear"]
    assert ("note", "", "on same", "same") in world.edits()
    listed = {row["key"]: row["reason"] for row in world.run(items.look)}
    assert set(listed) == {keys["gone"], keys["split"], keys["crowd a"]}
    assert len(set(listed.values())) == 3

    newest = client.get("/api/v1/changes").json()["changes"][0]
    assert (newest["source"], newest["edit"]) == ("worker", {"kind": "link"})
    [link] = client.get(f"/api/v1/changes/{newest['id']}").json()["changes"]
    assert (link["before"]["key"], link["after"]["key"]) == (keys["clear"], moved["clear"])

    # The next load moves it again, and an exact match takes an item off the list.
    third = world.load("again", ("clear", 1.1), ("gone", 5), ("split", 10.1), version="3")
    world.run(items.relink)
    assert third["clear"] != moved["clear"]
    assert ("note", "", "on clear", "clear") in world.edits()
    assert keys["gone"] not in {row["key"] for row in world.run(items.look)}

    # The owner decides about the rest.
    from airsweeper.viewer import ids

    where = ids.recording(recording)
    world.run(lambda conn: items.link(conn, keys["split"], where, third["split"]))
    assert ("note", "", "on split", "split") in world.edits()
    world.run(lambda conn: items.keep(conn, keys["crowd a"], where))
    world.run(items.relink)
    assert "on crowd a" in [row[2] for row in world.edits()]
    assert {row["key"] for row in world.run(items.look)} == {keys["same"]}

    # A link can be undone, and the worker does not make it again.
    chosen = client.get("/api/v1/changes").json()["changes"][0]["id"]
    assert (
        client.post(f"/api/v1/changes/{chosen}/undo", json={}).json()["summary"] == "1 of 1 undone"
    )
    world.run(items.relink)
    assert {row["key"] for row in world.run(items.look)} == {keys["same"], keys["split"]}
    client.post(f"/api/v1/changes/{chosen}/redo", json={})
    assert {row["key"] for row in world.run(items.look)} == {keys["same"]}


def test_a_rebuild_with_the_same_numbers_is_noticed(world: World) -> None:
    keys = nine(world)
    change(world.browser(), "note", "moved", keys[1])

    def check() -> int:
        async def go() -> None:
            db = Database(world.settings.read_dsn, world.settings.edit_dsn)
            await db.open()
            try:
                await items.after_a_load(db)
            finally:
                await db.close()

        asyncio.run(go())
        return world.pg.execute("SELECT max(id) FROM radio.event").fetchone()[0]

    before = check()
    world.pg.execute("DROP SCHEMA radio CASCADE; CREATE SCHEMA radio")
    world.build()
    moved = world.load("nine", *((f"invented {n}", n + 0.05) for n in range(9)), version="2")
    assert moved["invented 1"] != keys[1]
    assert check() == before
    assert world.edits() == [("note", "", "moved", "invented 1")]


# Orders of loads and checks around an edited item A. B and C are like it and 0.1 s and 0.2 s later.
# "+B" and "-A" change single rows, so the others keep their row numbers. "-A+B" is one load, and
# "=AB" is a load that replaces all rows. ">" makes all times one second later. "edit" is another edit of A, which checks it as well.
@pytest.mark.parametrize(
    ("steps", "place", "state"),
    [
        # B was seen beside A, so it is not A.
        ("=A note +B check -A check", "A", "look"),
        ("=A note +B edit -A check", "A", "look"),
        ("=A note =AB check =B check", "A", "look"),
        ("=A note =AB check -A check", "A", "look"),
        ("=A note +B check check -A check", "A", "look"),
        ("=AB note -A check", "A", "look"),
        ("=AB note check =B check", "A", "look"),
        # B came as A went.
        ("=A note -A+B check", "B", "linked"),
        ("=A note =B check", "B", "linked"),
        # Nobody looked in between. The rows are the same as after a move, so it counts as one.
        ("=A note +B -A check", "B", "linked"),
        ("=A note =AB =B check", "B", "linked"),
        # A was seen to be gone before B came.
        ("=A note -A check +B check", "A", "look"),
        # B went away again, so A is alone once more.
        ("=A note +B check -B check -A+C check", "C", "linked"),
        ("=AB note -B check -A+C check", "C", "linked"),
        # The same after a move.
        ("=A note -A+B check -B+C check", "C", "linked"),
        ("=A note -A+B check +C check -B check", "B", "look"),
        # The recording's start was corrected, so all times changed. D is where A was before that.
        ("=A note > check -A+B check", "B", "linked"),
        ("=A note > check -A+D check", "A", "look"),
        # A comes back.
        ("=A note +B check -A check +A check", "A", "linked"),
    ],
)
def test_the_order_of_loads_and_checks(world: World, steps: str, place: str, state: str) -> None:
    client = world.browser()
    seconds = {"A": 1.0, "B": 1.1, "C": 1.2, "D": 0.0, "far": 30.0}
    keys: dict[str, str] = {}
    for number, step in enumerate(steps.split()):
        if step == "check":
            world.run(items.relink)
        elif step == "note":
            change(client, "note", "mine", keys["A"])
        elif step == "edit":
            change(client, "favourite", True, keys["A"])
        elif step == ">":
            world.pg.execute("UPDATE radio.event SET t=t+interval '1 second'")
        elif step.startswith("="):
            rows = [(name, seconds[name]) for name in (*step[1:], "far")]
            keys |= world.load("order", *rows, version=str(number))
        else:
            with world.pg.transaction():
                for sign, name in zip(step[::2], step[1::2], strict=True):
                    key = keys.setdefault(name, digest(name))
                    if sign == "-":
                        world.pg.execute("DELETE FROM radio.event WHERE event_key=%s", (key,))
                        continue
                    world.pg.execute(
                        """INSERT INTO radio.event(t,sample_start,freq_hz,uid,event_key_bytes,
                            recording_id,protocol_id,decoder_id,kind,checked)
                        SELECT t+%(by)s*interval '1 second',sample_start,freq_hz,
                            left(%(key)s,32)::uuid,decode(%(key)s,'hex'),recording_id,protocol_id,decoder_id,
                            kind,checked
                        FROM radio.event WHERE event_key=%(far)s""",
                        {"by": seconds[name] - seconds["far"], "key": key, "far": keys["far"]},
                    )
    assert world.pg.execute(
        """SELECT i.key,i.state,e.value FROM viewer.edit e JOIN viewer.item i ON i.id=e.item
        WHERE e.kind='note'"""
    ).fetchall() == [(keys[place], state, "mine")]


def test_a_moved_item_shows_its_note_before_the_worker_has_looked(world: World) -> None:
    keys = nine(world)
    client = world.browser()
    change(client, "note", "mine", keys[1])
    new = world.load("nine", ("invented 1", 1.05), version="2")["invented 1"]
    # The page shows the new item without a note, because nobody has linked it yet.
    refused = change(client, "note", "blind", new, status=409)["error"]
    assert (refused["yours"], refused["current"]) == ("blind", "mine")
    change(client, "note", "both", new, was="mine")
    assert world.edits() == [("note", "", "both", "invented 1")]
    # A page from before the move still means the same item.
    change(client, "note", "all", keys[1], was="both")
    assert world.edits() == [("note", "", "all", "invented 1")]
    assert world.run(items.look) == []


@pytest.mark.parametrize(
    ("kind", "old", "new", "more"),
    [
        ("note", "mine", "stale", {}),
        ("correction", "mine", "stale", {"subject": "text"}),
        ("tag", True, True, {"tag": "wrong"}),
        ("favourite", True, True, {}),
    ],
)
def test_a_stale_page_cannot_write_on_an_item_that_is_gone(
    world: World, kind: str, old: Any, new: Any, more: dict
) -> None:
    keys = nine(world)
    client = world.browser()
    change(client, kind, old, keys[1], **more)
    world.load("nine", *((f"invented {n}", n) for n in range(9) if n != 1), version="2")
    before, history = world.edits(), client.get("/api/v1/changes").json()
    for value in (new, None):
        for some in ([keys[1]], keys[:3]):
            refused = change(client, kind, value, *some, status=404, was=old, **more)
            assert refused["error"]["code"] == "no_item"
    world.pg.execute("DROP SCHEMA radio CASCADE")
    refused = change(client, kind, None, keys[1], status=404, was=old, **more)
    assert refused["error"]["code"] == "no_item"
    after = world.pg.execute("SELECT kind,value FROM viewer.edit").fetchall()
    assert after == [(row[0], row[2]) for row in before]
    assert client.get("/api/v1/changes").json() == history


def test_the_lowest_writes_check_for_themselves(world: World) -> None:
    """A caller that asks nothing first, as a later part of the viewer might."""
    keys = nine(world)
    client = world.browser()
    for key in keys[:3]:
        change(client, "note", "mine", key)
    world.load("nine", *((f"invented {n}", n) for n in range(9) if n != 1), version="2")
    change(client, "note", "newer", keys[2], was="mine")
    number = dict(world.pg.execute("SELECT key,id FROM viewer.item").fetchall())
    zero, gone, newer = (number[key] for key in keys[:3])

    async def write(conn: Any) -> Any:
        edit = store.Edit("note", "blind")
        seq, _ = await store.new_set(conn, store.describe(edit), "hand")
        return await store.write(conn, seq, edit, dict.fromkeys([zero, gone, newer], "mine"))

    left = world.run(write)
    assert left == {gone: store.Left(store.GONE, "mine"), newer: store.Left(store.LATER, "newer")}
    values = world.pg.execute("SELECT item,value FROM viewer.edit").fetchall()
    assert dict(values) == {zero: "blind", gone: "mine", newer: "newer"}

    async def link(conn: Any) -> int:
        place: dict[str, Any] = {
            "recording": digest("nine")[:32],
            "kind": "message",
            "protocol": None,
        }
        place |= {"freq_hz": 1, "t": "2025-01-01T10:00:00Z", "sample": 1}
        return await store.link(conn, [(zero, place, place | {"key": "f" * 64})], "hand")

    assert world.run(link) == 0
    # Saying "listed" is no way round either: this item is not on the list.
    with pytest.raises(Problem, match="not in the search copy"):
        remove = store.Edit("note", None)
        world.run(lambda conn: store.save(conn, remove, [gone], "mine", listed=True))
