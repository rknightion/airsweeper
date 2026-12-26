"""Search invented voice events through the same HTTP routes as the player."""

import shutil
import sqlite3
import subprocess
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from airsweeper import listen_store
from airsweeper.config import Config, Web
from airsweeper.storage import Folder
from airsweeper.web import create_app

API = "/api/conversations"


def _store(folder):
    path = folder / "listen.db"
    row = {
        "mode": "dmr",
        "slot": 1,
        "source": "alpha",
        "destination": "42",
        "group": True,
        "frequency_hz": 440000000,
        "utc": "2025-01-01T09:00:00Z",
        "seconds": 2,
        "status": "audio",
        "file": "part.mp3",
        "recording": "scene",
    }
    msg = {
        "mode": "data",
        "frequency_hz": 440000000,
        "utc": "2025-01-01T09:00:01Z",
        "recording": "scene",
        "passed": True,
        "check": "synthetic",
        "decoded": {"text": "<img src=x> blue"},
    }
    with listen_store.run(path, {}) as (db, run):
        listen_store.write(
            db,
            run,
            folder,
            [
                ("calls", row),
                ("calls", dict(row, utc="2025-01-01T09:00:04Z", source="beta")),
                ("calls", dict(row, utc="2025-01-01T09:01:04Z", destination="73")),
                ("messages", msg),
                ("messages", dict(msg, utc="2025-01-01T09:00:01.5Z", slot=2)),
                ("messages", dict(msg, frequency_hz=441000000)),
                ("messages", dict(msg, recording="other")),
                ("messages", dict(msg, utc="2025-01-01T09:00:03Z")),
                ("messages", dict(msg, passed=False, decoded={"text": "unverified"})),
            ],
        )
        db.execute("""CREATE VIEW transcript_document AS
            SELECT 2 AS call,'<script>hello</script>' AS text""")
        db.execute("""CREATE VIEW transcript_speakers AS SELECT conversation, call,
            'Speaker B' AS label FROM conversation_members WHERE call=2""")
    return path


def _client(folder, **options):
    return TestClient(
        create_app(Folder(folder), Config(web=Web(**options))),
        base_url="http://localhost",
        client=("127.0.0.1", 5555),
    )


def test_search_and_moment(tmp_path):
    path = _store(tmp_path)
    with _client(tmp_path) as client:
        assert client.get(API).status_code == 404
    with _client(tmp_path, conversation_database=path.name) as client:
        filters = {
            "words": "HELLO",
            "low": 440000000,
            "high": 440000000,
            "type": "DMR",
            "from": "2025-01-01T09:00:03",
            "to": "2025-01-01T09:00:05",
            "radio": "beta",
            "group": "42",
        }
        reply = client.get(API, params=filters)
        assert reply.status_code == 200
        assert reply.headers["cache-control"] == "no-store"
        assert str(tmp_path) not in reply.text
        [group] = reply.json()["items"]
        assert [p["speaker"] for p in group["parts"]] == ["alpha", "Speaker B"]
        assert group["parts"][1]["transcript"] == "<script>hello</script>"
        assert [m["text"] for m in group["messages"]] == ["<img src=x> blue"]
        assert client.get(API, params={"words": "blue"}).json()["items"] == [group]
        for field, value in (
            ("group", "73"),
            ("radio", "alpha"),
            ("low", 441000000),
            ("type", "am"),
            ("to", "2025-01-01T09:00:04"),
            ("words", "unverified"),
        ):
            assert client.get(API, params={**filters, field: value}).json()["items"] == []
        assert client.get(API, params={"low": "bad"}).status_code == 400
        assert client.get(API, params={"from": "noon"}).status_code == 400
        assert client.get(API, headers={"host": "other.example"}).status_code == 403


def test_private_player(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is not installed")
    path = _store(tmp_path)
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-i",
            "pipe:0",
            str(tmp_path / "part.mp3"),
        ],
        input=bytes(64000),
        check=True,
        timeout=10,
    )
    with _client(tmp_path, conversation_database=path.name) as client:
        key = client.get(API, params={"group": "42"}).json()["items"][0]["id"]
        url = f"{API}/{key}.mp3"
        audio = client.get(url)
        assert audio.status_code == 200 and audio.headers["content-type"] == "audio/mpeg"
        pcm = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "pipe:1"],
            input=audio.content,
            capture_output=True,
            check=True,
            timeout=10,
        )
        assert 5 <= len(pcm.stdout) / 32000 < 5.2
        assert client.get(url, headers={"range": "bytes=0-99"}).status_code == 206
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE calls SET encrypted=1")
        assert client.get(url).status_code == 404
        assert client.get(API, params={"words": "hello"}).json()["items"] == []
        assert client.get(f"{API}/other.mp3").status_code == 404


def test_browser_feed(tmp_path, monkeypatch):
    from airsweeper import listen_feed

    source = _store(tmp_path)
    page = tmp_path / "page.db"
    original = tmp_path / "part.mp3"
    cleaned = tmp_path / "part.listening.mp3"
    original.write_bytes(b"original")
    cleaned.write_bytes(b"cleaned")
    monkeypatch.setattr(listen_feed, "_BATCH", 1)
    with closing(sqlite3.connect(source, timeout=0)) as writer:
        writer.execute("UPDATE calls SET seconds=0.5 WHERE id=2")
        writer.execute("UPDATE calls SET encrypted=1 WHERE id=3")
        writer.execute("UPDATE recordings SET seconds=3600")
        writer.commit()

        def check_read_released(name, root):
            # A pinned source snapshot would prevent truncation here.
            writer.execute("UPDATE recordings SET seconds=3600")
            writer.commit()
            assert writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
            return False

        monkeypatch.setattr(listen_feed, "_quiet", check_read_released)
        listen_feed.publish(source, page, tmp_path)
        with _client(tmp_path, conversation_database=page.name) as client:
            response = client.get(API).json()
            assert response["feed"]["hours"] == 2
            encrypted, clear = response["items"]
            assert encrypted["parts"][0]["encrypted"]
            assert not encrypted["parts"][0]["playable"]
            assert [m["text"] for m in clear["messages"]] == ["<img src=x> blue"]
            assert len(clear["parts"]) == 1
            assert clear["parts"][0]["cleaned"]
            url = f"{API}/{clear['id']}.mp3"
            assert client.get(url).content == b"cleaned"
            assert client.get(url + "?original=1").content == b"original"
            assert not client.get(API + "?words=hello").json()["items"]
            assert client.get(API + "?words=hello&all=1").json()["items"]
            speech = tmp_path / "speech.db"
            with closing(sqlite3.connect(speech)) as other:
                writer.backup(other)
                other.execute("DROP VIEW transcript_document")
                other.execute(
                    "CREATE VIEW transcript_document AS SELECT 1 AS call,'separate' AS text"
                )
            listen_feed.publish(source, page, tmp_path, speech)
            assert client.get(API + "?words=separate").json()["items"]
            writer.execute("DROP VIEW transcript_document")
            writer.execute("CREATE VIEW transcript_document AS SELECT 1 AS call,'later' AS text")
            writer.execute("INSERT INTO recordings(path,seconds) VALUES('next',3600)")
            writer.commit()
            monkeypatch.setattr(listen_feed, "_quiet", lambda *_: pytest.fail("old audio reopened"))
            listen_feed.publish(source, page, tmp_path)
            new = client.get(API + "?words=later").json()
            assert new["feed"]["hours"] == 3 and len(new["items"]) == 1
            writer.execute("INSERT INTO recordings(path,seconds) VALUES('partial',3600)")
            writer.commit()

            def fail(*args):
                raise OSError("interrupted")

            monkeypatch.setattr(listen_feed, "_recording", fail)
            with pytest.raises(OSError, match="interrupted"):
                listen_feed.publish(source, page, tmp_path)
            assert client.get(API + "?words=later").json() == new
    assert original.read_bytes() == b"original" and cleaned.read_bytes() == b"cleaned"


def test_shared_page(tmp_path, monkeypatch):
    from airsweeper import listen_feed, listen_shared
    from airsweeper.harvest.bundles import sha

    monkeypatch.setattr(listen_feed, "_quiet", lambda name, root: False)
    source = _store(tmp_path)
    page = tmp_path / "page.db"
    listen_feed.publish(source, page, tmp_path)
    root = tmp_path / "results"
    old = root / "legacy"
    (old / "audio").mkdir(parents=True)
    (old / "audio/part.mp3").write_bytes(b"prior")
    plan = "a" * 64
    folder = root / plan / "4/3"
    (folder / "audio").mkdir(parents=True)
    (folder / "audio/part.mp3").write_bytes(b"new audio")
    (folder / "audio/part.listening.mp3").write_bytes(b"new cleaned")
    result = folder / "harvest.db"
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(result)) as db:
        src.backup(db)
        db.execute("DELETE FROM recordings WHERE id=2")
        db.execute("DELETE FROM calls WHERE id!=1")
        db.execute("UPDATE calls SET event_key=?,utc=replace(utc,'2025','2026')", ("b" * 64,))
        db.execute("UPDATE messages SET utc=replace(utc,'2025','2026')")
        db.commit()
    manifest = folder / "manifest.json"
    manifest.write_text("{}")
    index = tmp_path / "jobs.csv"
    index.write_text(f"{plan},1,,1,{plan}\n{plan},2,,2,{plan}\n{plan},4,3,,{sha(manifest)}\n")
    folder.chmod(0o700)
    with pytest.raises(ValueError, match="outside the sealed results"):
        listen_shared.publish(index, folder / "snapshot.db", root, old)
    assert not (folder / "snapshot.shared.lock").exists()
    for _ in range(2):
        listen_shared.publish(index, page, root, old)
    with _client(tmp_path, conversation_database=page.name, conversation_audio=str(root)) as client:
        data = client.get(API, params={"group": 42}).json()
        assert data["feed"]["recordings"] == 3
        new, prior = data["items"]
        assert not new["parts"][0]["cleaned"]
        assert [m["text"] for m in new["messages"]] == ["<img src=x> blue"]
        url = f"{API}/{new['id']}.mp3"
        assert client.get(url).content == b"new audio"
        assert client.get(url + "?original=1", headers={"Range": "bytes=0-2"}).content == b"new"
        assert prior["start"].startswith("2025")
        index.write_text(index.read_text().replace(",4,3,", ",4,5,"))
        with pytest.raises(ValueError, match="changed"):
            listen_shared.publish(index, page, root, old)
        root.rename(tmp_path / "away")
        assert client.get(API, params={"group": 42}).json() == data
        assert client.get(url).status_code == 404
