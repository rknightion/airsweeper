"""Exercise accepted-list publication through the shared feed and browser API."""

import csv
import json
from datetime import UTC, datetime

import pytest
from starlette.testclient import TestClient

from airsweeper import listen_feed, listen_shared, listen_store
from airsweeper.catalogue import Catalogue
from airsweeper.config import Config, Web
from airsweeper.harvest import bundles, store
from airsweeper.storage import Folder
from airsweeper.web import create_app
from tests.test_web_feed_receptions import API, _audio, _reception

PLAN = "a" * 64


def _attempt(root, ordinal, number, audio=None):
    attempt = root / PLAN / str(ordinal) / str(number)
    attempt.mkdir(parents=True, mode=0o700)
    (attempt / "audio").mkdir()
    row = _reception(ordinal, 0, f"take-{ordinal}", 1, 10)
    row["frequency_hz"] += 10000 * ordinal + number
    if audio is None:
        del row["file"]
    else:
        (attempt / "audio" / row["file"]).write_bytes(audio)
    with listen_store.run(attempt / "harvest.db", {}) as (db, run):
        listen_store.write(db, run, attempt / "audio", [("calls", row)])
        db.executescript(store.SCHEMA)
    bundles.seal(attempt)
    return bundles.sha(attempt / "manifest.json")


def publication_fixture(folder):
    """Generate a private empty page and 21 accepted results, including audible test tones."""
    Folder(folder).make()
    Catalogue(Folder(folder).catalogue).close()
    root, seed, page, index = (
        folder / name for name in ("results", "seed.db", "page.db", "index.csv")
    )
    legacy = root / "legacy"
    legacy.mkdir(parents=True, mode=0o700)
    with listen_store.run(legacy / "harvest.db", {}):
        pass
    listen_feed.publish(legacy / "harvest.db", seed, legacy)
    page.write_bytes(seed.read_bytes())
    page.chmod(0o600)
    tone = folder / "tone.mp3"
    _audio(tone, 1, 400, False)
    with index.open("w") as file:
        csv.writer(file).writerows(
            (PLAN, i, 1, "", _attempt(root, i, 1, tone.read_bytes() if i >= 19 else None))
            for i in range(1, 22)
        )
    (folder / "config.toml").write_text(
        '[web]\nconversation_database = "page.db"\nconversation_audio = "results"\n'
    )
    return index, page, root, legacy


def test_shared_publication_tracks_the_accepted_list(tmp_path, monkeypatch):
    index, page, root, legacy = args = publication_fixture(tmp_path)
    monkeypatch.setattr(listen_feed, "_quiet", lambda *_: False)

    class Clock(datetime):
        tick = 0

        @classmethod
        def now(cls, tz=None):
            cls.tick += 1
            return datetime(2025, 1, 1, 0, 0, cls.tick, tzinfo=UTC)

    monkeypatch.setattr(listen_shared, "datetime", Clock)
    app = create_app(
        Folder(tmp_path),
        Config(web=Web(conversation_database=page.name, conversation_audio="results")),
    )
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5555)) as client:

        def search(**query):
            response = client.get(API, params=query)
            assert response.status_code == 200, response.text
            return response.json()

        def status():
            response = client.get(API + "/status")
            assert response.status_code == 200, response.text
            return response.json()["feed"]

        old = search()["feed"]
        assert old["recordings"] == 0 and old.get("waiting") is None
        listen_shared.publish(*args)
        first = search()["feed"]
        assert first["recordings"] == 20
        assert first.get("waiting") == 1, (
            "shared publication must report one accepted recording waiting"
        )
        assert status() == {
            key: first[key] for key in ("recordings", "waiting", "refreshed", "revision")
        }
        assert search(low=440210001)["items"] == []

        attempt = root / PLAN / "21" / "1"
        parked = attempt.with_name("parked")
        attempt.rename(parked)
        with pytest.raises(FileNotFoundError):
            listen_shared.publish(*args)
        assert search()["feed"] == first
        assert status()["refreshed"] == first["refreshed"]
        parked.rename(attempt)

        listen_shared.publish(*args)
        second = status()
        assert (second["recordings"], second["waiting"]) == (21, 0)
        assert second["refreshed"] != first["refreshed"] and second["revision"] != first["revision"]
        [added] = search(low=440210001)["items"]
        reply = client.get(f"{API}/{added['id']}.mp3", params={"original": 1})
        assert reply.content == (tmp_path / "tone.mp3").read_bytes()
        listen_shared.publish(*args)
        unchanged = status()
        assert unchanged["refreshed"] != second["refreshed"]
        assert unchanged["revision"] == second["revision"]

        overlay = tmp_path / "release.json"
        replacement = _attempt(root, 21, 2)
        with index.open() as file:
            jobs = [
                {
                    "ordinal": int(i),
                    "legacy": None,
                    "layers": [
                        {
                            "plan": PLAN,
                            "artifact": 2 if i == "21" else 1,
                            "legacy": None,
                            "digest": replacement if i == "21" else digest,
                            "readers": ["dmr"],
                        }
                    ],
                }
                for _, i, _, _, digest in csv.reader(file)
            ]
        overlay.write_text(json.dumps({"recordings": jobs}))
        listen_shared.publish(overlay, page, root, legacy, seed=tmp_path / "seed.db")
        release = status()
        assert (release["recordings"], release["waiting"]) == (21, 0)
        assert release["revision"] != unchanged["revision"]
        assert search(low=440210001, high=440210001)["items"] == []
        assert search(low=440210002, high=440210002)["items"]
        listen_shared.publish(overlay, page, root, legacy, seed=tmp_path / "seed.db")
        assert status()["revision"] == release["revision"]
