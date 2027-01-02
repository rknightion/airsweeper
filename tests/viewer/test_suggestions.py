"""Review invented candidates through the file command and the viewer."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from airsweeper import cli, listen_search, listen_store
from airsweeper.viewer.api import suggestions as suggestions_api
from tests.test_suggest_names import CLEAR, FIRST, MISSING, TIED, proposals
from tests.viewer import data
from tests.viewer.data import calls
from tests.viewer.data.suggestions import CHANNEL, GROUP, RADIO, candidate, targets
from tests.viewer.test_edits import World, change, digest, world
from tests.viewer.test_refresh import catch_up, load

pytest_plugins = ["tests.test_listen_search"]
__all__ = ["world"]

PATH = "/api/v1/edits/suggestions"


def import_file(world: World, rows, *, mode=0o600, version=1):
    path = world.folder / "suggestions.json"
    path.write_text(json.dumps({"version": version, "suggestions": rows}))
    path.chmod(mode)
    return cli.main(["viewer", "import-suggestions", str(path), "--config", str(world.config)])


def test_manual_choice_and_undo(world: World) -> None:
    assert import_file(world, targets()) == cli.OK
    client = world.browser()
    assert client.get("/api/v1/edits/names").json() == {"names": []}
    assert client.get("/api/v1/changes").json()["changes"] == []
    queue = client.get(PATH).json()["suggestions"]
    assert [one["subject"] for one in queue] == [CHANNEL, GROUP, RADIO]
    assert queue[0]["count"] == 2 and queue[0]["possible"] == "EX Lantern"
    assert "candidates" not in queue[0]
    found = client.get(PATH, params={"subject": CHANNEL}).json()["suggestions"][0]
    first, second = found["candidates"]
    assert first == candidate() | {"id": first["id"], "context_only": False}
    reply = client.post(PATH + "/" + second["id"], json={"action": "accept", "value": "EX New"})
    assert reply.status_code == 200, reply.text
    assert world.edits() == [("name", CHANNEL, "EX New", None)]
    assert client.get(PATH, params={"subject": CHANNEL}).json()["suggestions"] == []
    matched = client.get(PATH, params={"match": ["channel:dmr:451000400", GROUP]}).json()
    assert [(s["subject"], s["name"]) for s in matched["suggestions"]] == [
        (CHANNEL, "EX New"),
        (GROUP, None),
    ]
    assert client.get(PATH, params={"match": "channel:nfm:451000400"}).json()["suggestions"] == []
    history = client.get("/api/v1/changes").json()["changes"]
    assert history[0]["edit"]["kind"] == "name" and history[0]["id"] == reply.json()["id"]
    undo = "/api/v1/changes/" + reply.json()["id"] + "/undo"
    assert client.post(undo, json={}).json()["counts"]["undone"] == 1
    assert not world.edits()
    assert client.get(PATH).json()["suggestions"] == queue
    group = client.get(PATH, params={"subject": GROUP}).json()["suggestions"][0]
    assert client.post(
        PATH + "/" + group["candidates"][0]["id"], json={"action": "accept"}
    ).is_success
    assert world.edits() == [("name", GROUP, "EX Lamps", None)]


def details(client, subject):
    return client.get(PATH, params={"subject": subject}).json()["suggestions"][0]["candidates"]


def test_refusal_follows_evidence_and_survives_restore(world: World) -> None:
    rows = targets()
    assert import_file(world, rows) == cli.OK
    client = world.browser()
    first, second = details(client, CHANNEL)
    action = PATH + "/" + first["id"]
    assert client.post(action, json={"action": "refuse"}).json() == {"refused": True}
    assert client.post(action, json={"action": "accept"}).status_code == 409
    assert details(client, CHANNEL) == [second]
    assert not world.edits()
    assert (
        cli.main(["viewer", "backup", str(world.folder), "--config", str(world.config)]) == cli.OK
    )
    world.pg.execute("DROP SCHEMA viewer CASCADE")
    backup = next(world.folder.glob("viewer-*.zip"))
    assert cli.main(["viewer", "restore", str(backup), "--config", str(world.config)]) == cli.OK
    assert details(client, CHANNEL) == [second]
    updated = rows[1]["candidates"][0]
    updated.update(version="2", name="EX LANTERN", source="Edited notes")
    updated["for"] = ["Same  channel", "same shift"]
    rows[1]["uses"] = 33
    assert import_file(world, [rows[1]]) == cli.OK
    assert [c["name"] for c in details(client, CHANNEL)] == ["EX Wick"]
    assert client.post(PATH + "/" + second["id"], json={"action": "accept"}).status_code == 409
    assert details(client, GROUP)[0]["name"] == "EX Lamps"
    updated["against"].append("Different shift today")
    assert import_file(world, [rows[1]]) == cli.OK
    assert [c["name"] for c in details(client, CHANNEL)] == ["EX LANTERN", "EX Wick"]


def test_import_generated_rankings_preserves_refusal(world: World) -> None:
    def load(updated: bool = False) -> None:
        path = proposals(world.folder, updated=updated)
        assert (
            cli.main(["viewer", "import-suggestions", str(path), "--config", str(world.config)])
            == cli.OK
        )

    load()
    client = world.browser()
    clear, tied, missing = (f"channel:dmr:{hz}" for hz in (CLEAR, TIED, MISSING))
    queue = {row["subject"]: row for row in client.get(PATH).json()["suggestions"]}
    assert queue[clear]["possible"] == FIRST
    assert queue[tied]["possible"] is None and missing not in queue
    tied_choice = details(client, tied)[0]["id"]
    assert (
        client.post(
            PATH + "/" + tied_choice, json={"action": "accept", "value": "EX Label"}
        ).status_code
        == 400
    )
    first, alternate = details(client, clear)
    assert client.post(PATH + "/" + first["id"], json={"action": "refuse"}).json() == {
        "refused": True
    }
    load(updated=True)
    (review,) = client.get(PATH, params={"subject": clear}).json()["suggestions"]
    assert review["possible"] is None and review["uses"] == 12
    (still_open,) = review["candidates"]
    assert still_open["context_only"] and still_open["for"] == alternate["for"]
    assert not world.edits()


def test_masked_and_stale_choices_cannot_name_things(world: World) -> None:
    rows = targets()
    rows[1]["candidates"] = [candidate(None), candidate("Example type") | {"context_only": True}]
    assert import_file(world, rows) == cli.OK
    client = world.browser()
    masked, context = details(client, CHANNEL)
    assert masked["name"] is None and masked["context_only"]
    for proposal in (masked, context):
        for body in ({"action": "accept"}, {"action": "accept", "value": "EX Label"}):
            assert client.post(PATH + "/" + proposal["id"], json=body).status_code == 400
    radio = PATH + "/" + details(client, RADIO)[0]["id"]
    for value in (" ", None, "x" * 121):
        assert client.post(radio, json={"action": "accept", "value": value}).status_code == 400
    assert not world.edits()
    change(world.browser(), "name", "EX Chosen", subject=RADIO)
    assert client.post(radio, json={"action": "accept"}).status_code == 409
    assert world.edits() == [("name", RADIO, "EX Chosen", None)]


def test_filtered_queue_and_atomic_bulk_refusal(world: World) -> None:
    rows = targets()
    rows[1]["candidates"][1]["source"] = "Example field notes"
    rows[2]["candidates"] = [candidate(None) | {"source": "Example field notes"}]
    assert import_file(world, rows) == cli.OK
    client = world.browser()
    overview = client.get(PATH + "/overview")
    assert overview.status_code == 200, "Open suggestion count is not available"
    assert overview.json() == {"open_count": 4}

    filters = {"source": "FIELD", "support": "name"}
    queue = client.get(PATH, params=filters).json()["suggestions"]
    assert [(row["subject"], row["possible"], row["count"]) for row in queue] == [
        (CHANNEL, "EX Wick", 1)
    ]
    found = client.get(PATH, params=filters | {"subject": CHANNEL}).json()["suggestions"][0]
    (wick,) = found["candidates"]
    assert datetime.fromisoformat(wick["imported_at"]).utcoffset() == timedelta(0)
    background = client.get(PATH, params={"support": "context"}).json()["suggestions"]
    assert [row["subject"] for row in background] == [RADIO]

    lamps = details(client, GROUP)[0]["id"]
    lantern = details(client, CHANNEL)[0]["id"]
    bulk = PATH + "/refuse"
    assert client.post(bulk, json={"ids": [lantern, lantern]}).status_code == 400
    assert client.post(PATH + "/" + lantern, json={"action": "refuse"}).is_success
    assert client.post(bulk, json={"ids": [lamps, lantern]}).status_code == 409
    assert details(client, GROUP)[0]["id"] == lamps
    assert client.post(bulk, json={"ids": [wick["id"], lamps]}).json() == {"refused": 2}
    assert client.get(PATH + "/overview").json() == {"open_count": 1}
    assert not world.edits()
    assert import_file(world, rows) == cli.OK
    assert client.get(PATH + "/overview").json() == {"open_count": 1}


def test_review_queue_pages_past_alias_named_targets(world: World) -> None:
    rows = []
    saved = []
    for index in range(201):
        hz = 452_000_000 + index * 1000
        rows.append(
            {
                "channel": {"protocol": "nxdn96", "hz": hz},
                "uses": 500 - index,
                "candidates": [candidate()],
            }
        )
        saved.append(f"channel:nxdn:{hz}")
    open_hz = 459_000_000
    rows.append(
        {
            "channel": {"protocol": "nxdn96", "hz": open_hz},
            "uses": 1,
            "candidates": [candidate("EX Open")],
        }
    )
    assert import_file(world, rows) == cli.OK
    world.pg.execute(
        """INSERT INTO viewer.edit(kind,subject,source,value)
        SELECT 'name',s,'hand',to_jsonb('Example Saved'::text)
        FROM unnest(%s::text[]) AS s""",
        (saved,),
    )
    client = world.browser()
    filters = {"source": "NOTEBOOK", "support": "name"}
    reply = client.get(PATH, params=filters).json()
    assert [row["subject"] for row in reply["suggestions"]] == [f"channel:nxdn96:{open_hz}"]
    assert reply["suggestions"][0]["possible"] == "EX Open"
    assert reply["more"] is False

    extra_hz = [open_hz + (index + 1) * 1000 for index in range(200)]
    extra = [
        {
            "channel": {"protocol": "nxdn96", "hz": hz},
            "uses": 1,
            "candidates": [candidate()],
        }
        for hz in extra_hz
    ]
    assert import_file(world, extra) == cli.OK
    reply = client.get(PATH, params=filters).json()
    assert [row["subject"] for row in reply["suggestions"]] == [
        f"channel:nxdn96:{hz}" for hz in [open_hz, *extra_hz[:199]]
    ]
    assert reply["more"] is True


def test_overview_pages_past_alias_named_candidates(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(suggestions_api, "_MAX_COUNT", 3)
    client = world.browser()
    assert client.get(PATH + "/overview").json() == {"open_count": 0}

    # Five candidates across four targets (exceeding the 4-row batch limit), all
    # closed by saved names under the canonical protocol spelling.
    alias_rows = [
        {
            "channel": {"protocol": "nxdn96", "hz": 453_000_000},
            "uses": 100,
            "candidates": [candidate("EX Alias One"), candidate("EX Alias Two")],
        },
        *[
            {
                "channel": {"protocol": "nxdn96", "hz": 453_001_000 + index * 1000},
                "uses": 90 - index,
                "candidates": [candidate(f"EX Alias {index + 3}")],
            }
            for index in range(3)
        ],
    ]
    saved = [f"channel:nxdn:{453_000_000 + index * 1000}" for index in range(4)]
    open_rows = [
        {
            "channel": {"protocol": "nxdn96", "hz": 454_000_000},
            "uses": 5,
            "candidates": [candidate("EX Open One"), candidate("EX Open Two")],
        }
    ]
    assert import_file(world, [*alias_rows, *open_rows]) == cli.OK
    # Place all five alias-named candidates ahead of the open ones in primary-key order
    # so the first SQL batch of four rows contains only excluded alias rows.
    for index, (cid,) in enumerate(
        world.pg.execute(
            """SELECT id FROM viewer.name_candidate
            WHERE subject LIKE 'channel:nxdn96:453%' ORDER BY subject,priority"""
        ).fetchall(),
        1,
    ):
        world.pg.execute(
            "UPDATE viewer.name_candidate SET id=%s WHERE id=%s",
            (f"00000000-0000-0000-0000-00000000000{index}", cid),
        )
    for index, (cid,) in enumerate(
        world.pg.execute(
            """SELECT id FROM viewer.name_candidate
            WHERE subject='channel:nxdn96:454000000' ORDER BY priority"""
        ).fetchall(),
        1,
    ):
        world.pg.execute(
            "UPDATE viewer.name_candidate SET id=%s WHERE id=%s",
            (f"ffffffff-ffff-ffff-ffff-fffffffffff{index}", cid),
        )
    world.pg.execute(
        """INSERT INTO viewer.edit(kind,subject,source,value)
        SELECT 'name',s,'hand',to_jsonb('Example Saved'::text)
        FROM unnest(%s::text[]) AS s""",
        (saved,),
    )

    # All five earlier alias-named candidates must be skipped without hiding open ones.
    assert client.get(PATH + "/overview").json() == {"open_count": 2}

    # Exact cap boundary: 3 actionable candidates is not capped.
    exact = {
        "channel": {"protocol": "nxdn96", "hz": 454_001_000},
        "uses": 4,
        "candidates": [candidate("EX Open Three")],
    }
    assert import_file(world, [exact]) == cli.OK
    assert client.get(PATH + "/overview").json() == {"open_count": 3}

    # One more actionable candidate crosses the cap and sets more=True.
    over = {
        "channel": {"protocol": "nxdn96", "hz": 454_002_000},
        "uses": 3,
        "candidates": [candidate("EX Open Four")],
    }
    assert import_file(world, [over]) == cli.OK
    assert client.get(PATH + "/overview").json() == {"open_count": 3, "more": True}

    # Refusing a candidate already closed under a sibling alias fails as stale
    # without recording a refusal.
    alias_candidate = world.pg.execute(
        "SELECT id::text FROM viewer.name_candidate WHERE subject=%s ORDER BY priority LIMIT 1",
        ("channel:nxdn96:453000000",),
    ).fetchone()[0]
    assert client.post(PATH + "/" + alias_candidate, json={"action": "refuse"}).status_code == 409
    assert client.post(PATH + "/refuse", json={"ids": [alias_candidate]}).status_code == 409
    assert world.pg.execute("SELECT count(*) FROM viewer.name_refusal").fetchone() == (0,)


def test_recent_call_preview_withholds_protected_words(world: World) -> None:
    talk = calls.recordings(
        calls.lamp(25, "outside"),
        calls.lamp(32, "inside"),
        calls.lamp(60, "nearby", frequency_hz=calls.CHANNEL + 400),
    )[0]
    path = world.folder / "preview.db"
    with listen_store.run(path, {}) as (db, run):
        listen_store.insert(db, run, data.AUDIO, talk.rows, talk.source)
    listen_search.sync(
        world.pg,
        path,
        owner=digest("preview owner"),
        part="events",
        digest=digest("preview events"),
    )
    keyed = dict(
        world.pg.execute(
            "SELECT c.mp3,e.event_key FROM radio.call c JOIN radio.event e ON e.id=c.event_id"
        ).fetchall()
    )
    calls.transcripts(
        world.pg, {name.rsplit("/", 1)[-1]: key for name, key in keyed.items() if name}
    )
    blocked_key = world.pg.execute(
        """UPDATE radio.call c SET restricted=true FROM radio.event e
        WHERE c.event_id=e.id AND c.mp3 LIKE '%ex-lamp-two.mp3' RETURNING e.event_key"""
    ).fetchone()[0]
    world.pg.execute(
        """INSERT INTO radio.document(event_id,part,t,freq_hz,protocol_id,text,text_hash)
        SELECT id,'transcript',t,freq_hz,protocol_id,'Example withheld words',gen_random_uuid()
        FROM radio.event WHERE event_key=%s""",
        (blocked_key,),
    )
    assert import_file(world, targets()) == cli.OK
    client = world.browser()
    response = client.get(PATH + "/preview", params={"subject": CHANNEL})
    assert response.status_code == 200, response.text
    recent = response.json()["calls"]
    assert len(recent) == 5
    assert all(row["freq_hz"] == calls.CHANNEL for row in recent)
    assert [row["t"] for row in recent] == sorted((row["t"] for row in recent), reverse=True)
    assert any(calls.WORDS in (row["text"] or "") for row in recent)
    blocked = next(row for row in recent if row["key"] == blocked_key)
    assert blocked["text"] is None and blocked["withheld"]
    assert client.get(PATH + "/preview", params={"subject": GROUP}).json() == {"calls": []}


def test_recent_call_preview_respects_transcript_verdicts(world: World) -> None:
    # A stored document is not a verdict. Give every fixture a transcript, including the
    # historical calls with no encryption metadata and the two newly restricted calls.
    historical = "accepted_without_observations"
    cases = {
        "dmr": [
            ("digital-missing", historical, {}, None, False, True),
            ("digital-null", historical, {"encrypted": None}, None, False, True),
            ("digital-clear", historical, {"encrypted": False}, None, False, True),
            ("observed-encrypted", None, {}, True, False, False),
            ("restricted", None, {}, False, True, False),
        ],
        "nfm": [
            ("analogue-missing", historical, {}, None, False, True),
            ("analogue-null", historical, {"encrypted": None}, None, False, True),
            ("analogue-protected", historical, {"encrypted": True}, None, False, False),
        ],
    }
    talk = data.Recording("preview-verdicts", "EX-Receiver", calls.SIX, calls.CHANNEL)
    for mode, calls_on_channel in cases.items():
        for index, (label, *_) in enumerate(calls_on_channel):
            talk.add("calls", mode, 10 * index, file=f"{label}.mp3", seconds=5, status="audio")
    path = world.folder / "preview-verdicts.db"
    with listen_store.run(path, {}) as (db, run):
        listen_store.insert(db, run, data.AUDIO, talk.rows, talk.source)
    listen_search.sync(
        world.pg,
        path,
        owner=digest("verdict owner"),
        part="events",
        digest=digest("verdict events"),
    )
    keys = {}
    for calls_on_channel in cases.values():
        for label, reason, fields, observed, restricted, _ in calls_on_channel:
            event, keys[label] = world.pg.execute(
                """SELECT e.id,e.event_key FROM radio.event e JOIN radio.call c ON c.event_id=e.id
                WHERE e.kind='call' AND NOT e.encrypted AND c.mp3 LIKE %s""",
                (f"%{label}.mp3",),
            ).fetchone()
            world.pg.execute(
                "UPDATE radio.event SET fields=%s WHERE id=%s AND kind='call'",
                (Jsonb(fields), event),
            )
            world.pg.execute(
                """UPDATE radio.call SET historical_reason=%s,observed_encrypted=%s,
                observed_available=%s,restricted=%s WHERE event_id=%s""",
                (reason, observed, True if reason is None else None, restricted, event),
            )
            world.pg.execute(
                """INSERT INTO radio.document(event_id,part,t,freq_hz,protocol_id,text,text_hash)
                SELECT id,'transcript',t,freq_hz,protocol_id,%s,gen_random_uuid()
                FROM radio.event WHERE id=%s AND kind='call'""",
                (f"Invented words for {label}", event),
            )
    assert (
        import_file(
            world,
            [
                {
                    "channel": {"protocol": mode, "hz": calls.CHANNEL},
                    "uses": 5,
                    "candidates": [candidate()],
                }
                for mode in cases
            ],
        )
        == cli.OK
    )
    client = world.browser()
    for mode, calls_on_channel in cases.items():
        response = client.get(
            PATH + "/preview", params={"subject": f"channel:{mode}:{calls.CHANNEL}"}
        )
        assert response.status_code == 200, response.text
        found = {row["key"]: row for row in response.json()["calls"]}
        for label, *_, can_show in calls_on_channel:
            row = found[keys[label]]
            assert row["withheld"] is not can_show, f"Unexpected transcript eligibility for {label}"
            assert row["text"] == (f"Invented words for {label}" if can_show else None)


def test_private_versioned_input_is_atomic(world: World, capsys) -> None:
    rows = targets()
    assert import_file(world, rows, mode=0o644) == cli.FAILED
    assert "chmod 600" in capsys.readouterr().err
    assert import_file(world, rows, version=2) == cli.FAILED
    assert import_file(world, [rows[0], rows[0]]) == cli.FAILED
    for bad in (
        {"identity": "EX"},
        {"uses": True},
        {"candidates": [candidate() | {"against": []}]},
        {"candidates": [candidate() | {"source": "EX\x00hidden"}]},
        {"tunings": [{}]},
    ):
        assert import_file(world, [rows[0], rows[1] | bad]) == cli.FAILED
        assert "EX" not in capsys.readouterr().err
    assert world.browser().get(PATH).json()["suggestions"] == []


def test_saved_scoped_talkgroup_hides_unscoped_suggestion(world: World) -> None:
    assert (
        import_file(
            world,
            [{"identity": GROUP, "uses": 4, "candidates": [candidate("EX Lamps")]}],
        )
        == cli.OK
    )
    made = data.Recording(
        "ex-scoped-suggestion",
        "EX-Receiver-1",
        datetime(2025, 10, 26, 6, tzinfo=UTC),
        data.TRUNKED,
    )
    made.heard(
        "dmr",
        1,
        frequency_hz=data.TRUNKED,
        decoded={
            "type": "control",
            "talkgroup": "EX-TG7",
            "group": True,
            "system": 72,
            "colour": 4,
        },
    )  # fmt: skip
    load(world, made)
    catch_up(world)
    client = world.browser()
    scoped = "dmr-group:sys%3A72:EX-TG7"
    params = {"filter": json.dumps({"identities": [{"id": scoped}], "routine": True})}
    reply = client.get("/api/v1/search", params=params)
    assert reply.status_code == 200, reply.text
    [item] = reply.json()["items"]
    assert item["suggestion"]["label"] == "EX Lamps"
    change(client, "name", "Dispatch", subject=scoped, was=None)
    catch_up(world)
    reply = client.get("/api/v1/search", params=params)
    assert reply.status_code == 200, reply.text
    [item] = reply.json()["items"]
    assert "suggestion" not in item
    assert [
        (one["id"], one["name"], one["stored"])
        for one in item["identities"]
        if one["id"].startswith("dmr-group:")
    ] == [(scoped, "Dispatch", "Dispatch")]
