"""Check the SQLite conversation reader with placeholder text and file markers."""

from contextlib import closing

from airsweeper import listen_automatic, listen_feed, listen_store, listen_transcribe
from tests.test_web_conversations import API, _client


def _store(folder):
    path = folder / "listen.db"
    rows = []
    for i in range(1, 6):
        name = f"part-{i}.mp3"
        (folder / name).write_bytes(f"marker {i}".encode())
        rows.append(
            (
                "calls",
                {
                    "mode": "dmr",
                    "frequency_hz": 440000000 + i,
                    "utc": f"2025-01-01T00:00:0{i}Z",
                    "file": name,
                    "status": "audio",
                    "seconds": 0.5 if i == 5 else 2,
                    **({"encrypted": True} if i == 4 else {}),
                },
            )
        )
    rows.append(
        (
            "messages",
            {
                "mode": "data",
                "frequency_hz": 440000001,
                "utc": "2025-01-01T00:00:02Z",
                "passed": True,
                "check": "synthetic",
                "decoded": {"text": "[note]"},
            },
        )
    )
    with listen_store.run(path, {}) as (db, original):
        listen_store.write(db, original, folder, rows)
    with listen_store.run(path, {}, "transcript-fixture") as (db, latest):
        db.executescript(listen_transcribe._SCHEMA + listen_automatic._SCHEMA)
        db.executemany(
            """INSERT INTO call_transcripts VALUES(?,?,'v1','reviewed','v1','reviewer','v1',
                'transcribed',?,NULL,'[]',1)""",
            [(i, latest, f"[reviewed-{i}]") for i in range(1, 6)],
        )
        db.executemany(
            "INSERT INTO automatic_transcripts VALUES(?,?,?,?,?,?,NULL,'[]',NULL,?,1)",
            [
                (1, "x", "v1", original, 1, "[older-run]", None),
                (1, "b", "v1", latest, 1, "[model]", None),
                (1, "a", "v2", latest, 1, "[version-two]", None),
                (1, "a", "v1", latest, 1, "[version-one]", None),
                (1, "z", "v1", original, 0, "[priority]", None),
                (2, "a", "v1", latest, 0, "[failed-text]", "failed"),
                (3, "a", "v1", latest, 0, None, "failed"),
                (4, "a", "v1", latest, 0, "[encrypted-text]", None),
            ],
        )
    return path


def test_sqlite_conversation_transcripts_and_audio(tmp_path, monkeypatch):
    path = _store(tmp_path)
    with _client(tmp_path, conversation_database=path.name) as client:
        response = client.get(API)
        assert response.status_code == 200
        hidden, encrypted, fallback, failed, automatic = response.json()["items"]
        assert [
            item["parts"][0]["transcript"] for item in (hidden, encrypted, fallback, failed)
        ] == [
            "[reviewed-5]",
            None,
            "[reviewed-3]",
            None,
        ]
        part = automatic["parts"][0]
        assert part["transcript"] == (
            "automatic, may contain mistakes\nz (v1) [priority]\na (v1) [version-one]\n"
            "a (v2) [version-two]\nb (v1) [model]\nx (v1) [older-run]"
        )
        assert part["playable"] and not part["encrypted"]
        assert encrypted["parts"][0]["encrypted"] and not encrypted["parts"][0]["playable"]
        for words, expected in (
            ("[VERSION-ONE]", [automatic]),
            ("[note]", [automatic]),
            ("[reviewed-3]", [fallback]),
            ("[reviewed-1]", []),
            ("[reviewed-2]", []),
            ("[failed-text]", []),
            ("[encrypted-text]", []),
        ):
            assert client.get(API, params={"words": words}).json()["items"] == expected
        assert client.get(f"{API}/{automatic['id']}.mp3").content == b"marker 1"
        assert client.get(f"{API}/{encrypted['id']}.mp3").status_code == 404

    # Publish the real feed schema without opening audio or running any reader.
    monkeypatch.setattr(listen_feed, "_quiet", lambda *_: False)
    page = tmp_path / "page.db"
    listen_feed.publish(path, page, tmp_path)
    with _client(tmp_path, conversation_database=page.name) as client:
        assert client.get(API, params={"words": "[reviewed-5]"}).json()["items"] == []
        assert client.get(API, params={"words": "[reviewed-5]", "all": "1"}).json()["items"] == [
            hidden
        ]
        url = f"{API}/{hidden['id']}.mp3"
        assert client.get(url).status_code == 404
        assert client.get(url, params={"all": "1"}).content == b"marker 5"


def _trace_reads(monkeypatch):
    statements = []
    open_store = listen_store._open

    def traced(*args, **kwargs):
        db = open_store(*args, **kwargs)
        if kwargs.get("read_only"):
            db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(listen_store, "_open", traced)
    return statements


def _plans(path, statements):
    with closing(listen_store._open(path, read_only=True)) as db:
        return [
            [row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}")]
            for sql in dict.fromkeys(statements)
            if sql.startswith("WITH parts AS (")
        ]


def test_sqlite_conversation_lookup_plans(tmp_path, monkeypatch):
    path = _store(tmp_path)
    statements = _trace_reads(monkeypatch)
    with _client(tmp_path, conversation_database=path.name) as client:
        response = client.get(API)
        assert response.status_code == 200
        assert client.get(API, params={"words": "[version-one]"}).status_code == 200
        plans = _plans(path, statements)
        assert plans
        for plan in plans:
            assert "MATERIALIZE automatic_document" not in plan, (
                "SQLite conversation lookup materialised automatic_document"
            )
        assert any(
            step.startswith("SEARCH ") and "automatic_transcripts_1 (call=?)" in step
            for plan in plans
            for step in plan
        )
        assert not any(
            step.startswith("SCAN ") and "automatic_transcripts" in step
            for plan in plans
            for step in plan
        )

        statements.clear()
        key = response.json()["items"][-1]["id"]
        assert client.get(f"{API}/{key}.mp3").content == b"marker 1"
        [audio_plan] = _plans(path, statements)
        assert not any("automatic_" in step or "transcript" in step for step in audio_plan)
