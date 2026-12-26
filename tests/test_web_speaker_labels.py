"""Read saved speaker metadata through the Conversations API without using speech."""

import sqlite3
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from airsweeper import listen_feed, listen_shared, listen_store
from airsweeper.config import Config, Web
from airsweeper.storage import Folder
from airsweeper.web import create_app
from tests.test_web_feed_receptions import _audio

API = "/api/conversations"
VISIBLE = "2025-01-01T09:00:01.010000Z"


def speaker_fixture(folder, monkeypatch, schema, *, shared=False):
    root = folder / "results"
    legacy = root / "legacy"
    audio = legacy / "audio"
    audio.mkdir(parents=True)
    source = folder / "source.db"
    base = {
        "mode": "dmr",
        "frequency_hz": 440000000,
        "destination": "42",
        "group": True,
        "status": "audio",
    }
    parts = [
        ("00.000000", "early", 0.5, {"label": "speaker 1"}),
        ("01.000000", "preferred", 0.68, {"label": "speaker 9", "snr_db": 15}),
        ("01.010000", "visible", 0.73, {"label": "speaker 2", "snr_db": 10}),
        ("03.000000", "radio", 1, {"source": "speaker 2"}),
        ("05.000000", "unlabelled", 1, {}),
        ("10.000000", "other", 1, {"destination": "43", "source": "fixture-radio"}),
        ("20.000000", "sealed", 1, {"destination": "44", "encrypted": True}),
    ]
    labels, documents, rows = {}, {}, []
    for i, (second, name, duration, fields) in enumerate(parts):
        utc = f"2025-01-01T09:00:{second}Z"
        row = dict(base, receiver=name, recording=name, utc=utc, seconds=duration, **fields)
        if label := row.pop("label", None):
            labels[utc] = label
        if name in ("preferred", "visible", "sealed"):
            row["file"] = name + ".mp3"
            _audio(audio / row["file"], duration, 300 + 30 * i, False)
            documents[utc] = "fixture " + name
        rows.append(("calls", row))
    with listen_store.run(source, {}) as (db, run):
        listen_store.write(db, run, audio, rows)
        db.execute("CREATE TABLE fixture_text(call INTEGER PRIMARY KEY,text TEXT)")
        db.execute("CREATE VIEW transcript_document AS SELECT * FROM fixture_text")
        db.executemany(
            "INSERT INTO fixture_text SELECT id,? FROM calls WHERE utc=?",
            [(text, utc) for utc, text in documents.items()],
        )
        recordings = db.execute("SELECT id FROM recordings").fetchall()
    page = source
    if shared:
        page = folder / "page.db"
        # Visibility here comes from duration, not an optional audio dependency.
        monkeypatch.setattr(listen_feed, "_quiet", lambda *_: False)
        listen_feed.publish(source, page, audio)
    if schema != "absent":
        with closing(sqlite3.connect(page)) as db, db:
            table = "transcript_speakers" if schema == "table" else "fixture_labels"
            db.execute(f"CREATE TABLE {table}(conversation,call INTEGER PRIMARY KEY,label,method)")
            db.executemany(
                f"""INSERT INTO {table} SELECT m.conversation,c.id,?,'audio'
                FROM calls c JOIN conversation_members m ON m.call=c.id WHERE c.utc=?""",
                [(label, utc) for utc, label in labels.items()],
            )
            db.execute(f"""INSERT INTO {table}
                SELECT s.conversation,c.id,'speaker 8','audio' FROM {table} s CROSS JOIN calls c
                WHERE s.label='speaker 2' AND c.source='fixture-radio'""")
            if schema == "view":
                db.execute("CREATE VIEW transcript_speakers AS SELECT * FROM fixture_labels")
    if shared:
        plan = "a" * 64
        index = folder / "jobs.csv"
        index.write_text("".join(f"{plan},{rid},,{rid},{plan}\n" for (rid,) in recordings))
        listen_shared.publish(index, page, root, legacy)
    app = create_app(
        Folder(folder),
        Config(web=Web(conversation_database=page.name, conversation_audio=root.name)),
    )
    return app, page, (audio / "visible.mp3").read_bytes()


def _items(client, **params):
    response = client.get(API, params=params)
    assert response.status_code == 200
    return response.json()["items"]


@pytest.mark.parametrize("schema", ["table", "view", "absent", "shared"])
def test_saved_speakers(tmp_path, monkeypatch, schema):
    shared = schema == "shared"
    app, page, visible_clip = speaker_fixture(
        tmp_path, monkeypatch, "table" if shared else schema, shared=shared
    )
    before = page.read_bytes()
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5555)) as client:
        [other] = _items(client, group=43)
        assert [p["speaker"] for p in other["parts"]] == ["fixture-radio"]
        [sealed] = _items(client, group=44)
        [part] = sealed["parts"]
        assert part["encrypted"] and not part["playable"] and part["transcript"] is None
        for query in ({}, {"all": 1}):
            assert client.get(f"{API}/{sealed['id']}.mp3", params=query).status_code == 404
        assert not _items(client, words="fixture sealed")

        [item] = _items(client, group=42)
        selected = [p for p in item["parts"] if not p["copy"]]
        if shared:
            visible = selected[0]
            assert visible["utc"] == VISIBLE and visible["transcript"] == "fixture visible"
            assert visible["playable"] and not visible["encrypted"]
            assert not _items(client, words="fixture preferred")
            [expanded] = _items(client, group=42, all=1)
            assert [p["utc"] for p in expanded["parts"] if p["playable"]] == [VISIBLE]
            assert [p["utc"] for p in expanded["parts"] if p["copy"]] == [
                "2025-01-01T09:00:01.000000Z"
            ]
            for query in ({}, {"all": 1}):
                audio = client.get(f"{API}/{item['id']}.mp3", params=query)
                assert audio.status_code == 200 and audio.content == visible_clip
            expected = ["speaker 2", "speaker 2", None]
        else:
            expected = ["speaker 1", "speaker 9", "speaker 2", None]
            if schema == "absent":
                expected = [None, None, "speaker 2", None]
        assert [p["speaker"] for p in selected] == expected, (
            "saved speaker labels must follow the selected reception"
        )
    assert page.read_bytes() == before
