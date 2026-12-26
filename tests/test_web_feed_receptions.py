"""Keep the playable copy and its text together in published browser feeds."""

import subprocess
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
from starlette.testclient import TestClient

from airsweeper import listen_feed, listen_shared, listen_store
from airsweeper.config import Config, Web
from airsweeper.storage import Folder
from airsweeper.synth.base import fm
from airsweeper.web import create_app

API = "/api/conversations"


def _reception(second, ms, name, seconds, snr, *, encrypted=False) -> dict:
    return {
        "mode": "dmr",
        "receiver": name,
        "recording": name,
        "frequency_hz": 440000000,
        "utc": f"2025-01-01T09:00:{second:02d}.{ms:03d}000Z",
        "seconds": seconds,
        "snr_db": snr,
        "status": "audio",
        "file": name + ".mp3",
        "encrypted": encrypted,
    }


def _audio(path, seconds, pitch, quiet):
    rate = 16000
    tone = fm(np.full(round(rate * seconds), pitch, dtype=float), rate).real
    pcm = (tone * (32 if quiet else 8000)).astype("<i2")
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(rate),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            str(path),
        ],
        input=pcm.tobytes(),
        check=True,
        timeout=10,
    )


def _write(path, audio, rows):
    with listen_store.run(path, {}) as (db, run):
        listen_store.write(db, run, audio, [("calls", row) for row in rows])
        db.execute("CREATE TABLE fixture_text(call INTEGER PRIMARY KEY,text TEXT)")
        db.execute("CREATE VIEW transcript_document AS SELECT * FROM fixture_text")
        db.executemany(
            "INSERT INTO fixture_text SELECT id,? FROM calls WHERE mp3=?",
            [("fixture " + row["receiver"], str(audio / row["file"])) for row in rows],
        )
        return [r[0] for r in db.execute("SELECT id FROM recordings ORDER BY id")]


def _items(client, **params):
    reply = client.get(API, params=params)
    assert reply.status_code == 200
    return reply.json()["items"]


@pytest.mark.parametrize("shared", [False, True], ids=["ordinary", "shared"])
def test_feed_prefers_visible_reception(tmp_path, monkeypatch, shared):
    rows = [
        _reception(0, 0, "short-strong", 0.68, 15),
        _reception(0, 10, "long-weak", 0.73, 10),
        _reception(10, 0, "short-weak", 0.68, 10),
        _reception(10, 10, "long-strong", 0.73, 15),
        _reception(20, 0, "quiet", 0.75, 25),
        _reception(20, 10, "audible-weak", 0.74, 10),
        _reception(20, 20, "audible-strong", 0.73, 15),
        _reception(30, 0, "hidden-weak", 0.68, 10),
        _reception(30, 10, "hidden-strong", 0.65, 15),
        _reception(40, 0, "sealed-short", 0.68, 15, encrypted=True),
        _reception(40, 10, "sealed-long", 0.73, 10, encrypted=True),
    ]
    root = tmp_path / "results"
    legacy = root / "legacy"
    audio = legacy / "audio"
    audio.mkdir(parents=True)
    plan = "a" * 64
    attempt = root / plan / str(len(rows)) / "1"
    if shared:
        attempt.mkdir(mode=0o700, parents=True)
        (attempt / "audio").mkdir()
    clips = {}
    for i, row in enumerate(rows):
        folder = attempt / "audio" if shared and row["receiver"] == "quiet" else audio
        clip = folder / row["file"]
        _audio(clip, row["seconds"], 300 + 30 * i, row["receiver"] == "quiet")
        clips[row["receiver"]] = clip.read_bytes()

    # Supply the measured visibility flag without an optional soundfile installation.
    monkeypatch.setattr(listen_feed, "_quiet", lambda name, _root: Path(name).name == "quiet.mp3")
    source, page = tmp_path / "source.db", tmp_path / "page.db"
    seed = [r for r in rows if not shared or r["receiver"] != "quiet"]
    carried = _write(source, audio, seed)
    listen_feed.publish(source, page, audio)
    if shared:
        _write(attempt / "harvest.db", attempt / "audio", [rows[4]])
        manifest = b"{}"
        (attempt / "manifest.json").write_bytes(manifest)
        index = tmp_path / "jobs.csv"
        index.write_text(
            "".join(f"{plan},{rid},,{rid},{plan}\n" for rid in carried)
            + f"{plan},{len(rows)},1,,{sha256(manifest).hexdigest()}\n"
        )
        listen_shared.publish(index, page, root, legacy)

    # Only read the already published snapshot. No source, decoder or refresh is needed.
    before = page.read_bytes()
    app = create_app(
        Folder(tmp_path),
        Config(web=Web(conversation_database=page.name, conversation_audio="results")),
    )
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5555)) as client:
        assert len(_items(client)) == 4, "default feed must keep each visible transmission"
        for i, name in ((1, "long-weak"), (3, "long-strong"), (6, "audible-strong")):
            row = rows[i]
            params = {"words": "fixture " + name, "from": row["utc"]}
            [item] = _items(client, **params)
            [part] = item["parts"]
            assert (part["utc"], part["seconds"], part["transcript"]) == (
                row["utc"],
                0.73,
                "fixture " + name,
            )
            assert part["playable"] and not part["copy"] and not part["encrypted"]
            [expanded] = _items(client, **params, all=1)
            assert [p for p in expanded["parts"] if p["playable"]] == [part]
            url = f"{API}/{item['id']}.mp3"
            for query in ({}, {"all": 1}):
                reply = client.get(url, params=query)
                assert reply.status_code == 200 and reply.content == clips[name]
        assert _items(client, words="fixture short-strong") == []
        assert _items(client, words="fixture audible-weak") == []

        hidden = {"words": "fixture hidden-strong"}
        assert _items(client, **hidden) == []
        [item] = _items(client, **hidden, all=1)
        assert [p["transcript"] for p in item["parts"] if p["playable"]] == [
            "fixture hidden-strong"
        ]
        url = f"{API}/{item['id']}.mp3"
        assert client.get(url).status_code == 404
        assert client.get(url, params={"all": 1}).content == clips["hidden-strong"]

        for query in ({}, {"all": 1}):
            [item] = _items(client, **{"from": rows[-2]["utc"], **query})
            assert all(
                p["encrypted"] and not p["playable"] and p["transcript"] is None
                for p in item["parts"]
            )
            assert client.get(f"{API}/{item['id']}.mp3", params=query).status_code == 404
    assert page.read_bytes() == before
