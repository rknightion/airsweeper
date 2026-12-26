"""Search and play generated calls after a shared transcript refresh."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from airsweeper import listen_automatic, listen_feed, listen_store, listen_transcribe
from airsweeper.config import Config, Web
from airsweeper.harvest import bundles, store
from airsweeper.storage import Folder
from airsweeper.web import create_app
from tests.test_web_feed_receptions import API, _audio, _items, _reception


def _write(folder, rows):
    path = folder / "harvest.db"
    with listen_store.run(path, {}) as (db, run):
        listen_store.write(db, run, folder / "audio", [("calls", row) for row in rows])
    return path


def _reviewed(db, name, text):
    db.execute(
        """INSERT INTO call_transcripts
        SELECT id,run,'fixture','reviewed','1','reviewer','1','transcribed',?,'en','[]',1
        FROM calls WHERE mp3 LIKE ?""",
        (text, f"%/{name}.mp3"),
    )


def _automatic(db, model, version, priority, text, failure=None):
    db.execute(
        """INSERT INTO automatic_transcripts
        SELECT id,?,?,run,?,?,'en','[]',1,?,0 FROM calls WHERE mp3 LIKE '%/target.mp3'""",
        (model, version, priority, text, failure),
    )


def shared_fixture(folder, release):
    root, seed, page = folder / "results", folder / "seed.db", folder / "page.db"
    legacy = root / "legacy"
    plan = "a" * 64
    ordinal = 1 if release else 2
    attempt = root / plan / str(ordinal) / "1"
    for result in (legacy, attempt):
        (result / "audio").mkdir(mode=0o700, parents=True)
        result.chmod(0o700)
    base = [_reception(i, 0, name, 0.6, 10) for i, name in ((0, "seed"), (10, "reviewed"))]
    base.append(_reception(20, 0, "seed-sealed", 0.6, 10, encrypted=True))
    later = [
        dict(_reception(30, 0, "target", 0.6, 10), mode="p25", encrypted=None),
        dict(_reception(40, 0, "sealed", 0.6, 10, encrypted=True), mode="p25"),
    ]
    if release:
        later.append(_reception(50, 0, "loser", 0.6, 10))
    for name, rows, result in (("legacy", base, legacy), ("later", later, attempt)):
        for i, row in enumerate(rows):
            uid = "carried" if release else name
            row.update(recording_uid=uid, recording=uid)
            _audio(
                result / "audio" / row["file"],
                0.6,
                300 + i * 100 + (50 if name == "later" else 0),
                False,
            )

    carried = _write(legacy, base)
    with closing(sqlite3.connect(carried)) as db, db:
        db.executescript(listen_transcribe._SCHEMA)
        _reviewed(db, "seed", "quartz seed")
        _reviewed(db, "reviewed", "quartz earlier")
        # An old seed can have a document for protected metadata even though the reader hides it.
        db.execute("DROP VIEW transcript_document")
        db.execute("CREATE VIEW transcript_document AS SELECT call,text FROM call_transcripts")
        _reviewed(db, "seed-sealed", "quartz sealed seed")
    listen_feed.publish(carried, seed, legacy / "audio")
    with closing(sqlite3.connect(_write(attempt, later))) as db:
        db.executescript(store.SCHEMA)
    bundles.seal(attempt)
    digest = bundles.sha(attempt / "manifest.json")
    index = folder / ("index.json" if release else "index.csv")
    if release:
        layers = [
            {
                "plan": plan,
                "artifact": None,
                "legacy": 1,
                "digest": bundles.sha(carried),
                "readers": ["dmr"],
            },
            {"plan": plan, "artifact": 1, "legacy": None, "digest": digest, "readers": ["p25"]},
        ]
        index.write_text(
            json.dumps({"recordings": [{"ordinal": 1, "legacy": 1, "layers": layers}]})
        )
    else:
        index.write_text(f"{plan},1,,1,{bundles.sha(carried)}\n{plan},2,1,,{digest}\n")
        page.write_bytes(seed.read_bytes())
        page.chmod(0o600)

    source = folder / "speech"
    source.mkdir(mode=0o700)
    unrelated = _reception(55, 0, "unrelated", 0.6, 10)
    # The target is ID 1 in this copy, but ID 4 in the page. The unrelated
    # event is ID 4 here and must not take the target's place.
    speech = _write(source, [later[0], later[1], base[1], unrelated, *later[2:]])
    with closing(sqlite3.connect(speech)) as db, db:
        db.execute("UPDATE calls SET encrypted=0 WHERE mp3 LIKE '%/sealed.mp3'")
        db.executescript(listen_transcribe._SCHEMA + listen_automatic._SCHEMA)
        _reviewed(db, "reviewed", "quartz reviewed")
        _reviewed(db, "sealed", "quartz protected")
        _reviewed(db, "target", "quartz fallback")
        _reviewed(db, "unrelated", "quartz collision")
        _reviewed(db, "loser", "quartz losing layer")
        _automatic(db, "general", "2", 1, "quartz first")
        _automatic(db, "special", "3", 0, "quartz extra")
    command = [
        sys.executable,
        "-m",
        "airsweeper.listen_shared",
        *map(str, (index, page, root, legacy)),
    ]
    if release:
        command += ["--seed", str(seed)]
    (folder / "config.toml").write_text(
        '[web]\nconversation_database = "page.db"\nconversation_audio = "results"\n'
    )
    return command, page, speech, attempt / "audio" / "target.mp3"


@pytest.mark.parametrize("release", [False, True], ids=["append", "release-overlay"])
def test_shared_transcripts_follow_event_keys(tmp_path, release):
    command, page, speech, clip = shared_fixture(tmp_path, release)

    def refresh(source=None):
        args = [] if source is None else ["--transcripts", str(source)]
        return subprocess.run(
            [*command, *args], check=False, capture_output=True, text=True, timeout=20
        )

    def publish(source=None):
        result = refresh(source)
        assert result.returncode == 0, result.stderr
        return result.stdout

    publish()
    app = create_app(
        Folder(tmp_path),
        Config(web=Web(conversation_database=page.name, conversation_audio="results")),
    )
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5555)) as client:

        def words(marker):
            return _items(client, words=marker, all=1)

        def check_target(marker, text):
            [item] = words(marker)
            [part] = item["parts"]
            assert part["utc"].startswith("2025-01-01T09:00:30.")
            assert part["transcript"] == text and part["playable"]
            reply = client.get(f"{API}/{item['id']}.mp3", params={"all": 1})
            assert reply.status_code == 200 and reply.content == clip.read_bytes()

        assert words("quartz first") == []
        before = speech.read_bytes()
        stdout = publish(speech)
        if not release:
            assert "Added 0 recordings" in stdout
        assert speech.read_bytes() == before
        check_target(
            "quartz first",
            "automatic, may contain mistakes\nspecial (3) quartz extra\ngeneral (2) quartz first",
        )
        assert words("quartz seed") and words("quartz reviewed")
        for marker in (
            "earlier",
            "protected",
            "sealed seed",
            "collision",
            "fallback",
            "losing layer",
        ):
            assert words("quartz " + marker) == []
        [sealed] = _items(client, **{"from": "2025-01-01T09:00:40Z", "all": 1})
        [part] = sealed["parts"]
        assert part["encrypted"] and not part["playable"] and part["transcript"] is None
        assert client.get(f"{API}/{sealed['id']}.mp3", params={"all": 1}).status_code == 404
        with closing(sqlite3.connect(page)) as db:
            assert not db.execute("""SELECT 1 FROM calls c LEFT JOIN documents d ON d.call=c.id
                WHERE c.encrypted AND (c.mp3 IS NOT NULL OR d.text IS NOT NULL)""").fetchall()
            ids = dict(db.execute("SELECT event_key,id FROM calls"))
        assert len(ids) == len(set(ids.values())) == 5
        with closing(sqlite3.connect(speech)) as db:
            [(target,)] = db.execute("SELECT event_key FROM calls WHERE id=1")
        assert ids[target] == 4

        with closing(sqlite3.connect(speech)) as db, db:
            db.execute(
                "UPDATE automatic_transcripts SET text='quartz corrected' WHERE model='general'"
            )
            db.execute("DELETE FROM call_transcripts WHERE text='quartz reviewed'")
        for _ in range(2):
            stdout = publish(speech)
            if not release:
                assert "Added 0 recordings" in stdout
            check_target(
                "quartz corrected",
                "automatic, may contain mistakes\nspecial (3) quartz extra\ngeneral (2) quartz corrected",
            )
            assert (
                words("quartz first") == words("quartz reviewed") == words("quartz earlier") == []
            )
            assert words("quartz seed")
            with closing(sqlite3.connect(page)) as db:
                assert dict(db.execute("SELECT event_key,id FROM calls")) == ids
        if not release:
            publish()
            assert words("quartz corrected") and not words("quartz earlier")
        previous = page.read_bytes()
        missing = tmp_path / "missing.db"
        assert refresh(missing).returncode != 0 and not missing.exists()
        assert page.read_bytes() == previous and words("quartz corrected")
        with closing(sqlite3.connect(speech)) as db, db:
            db.execute("DELETE FROM automatic_transcripts")
            _automatic(db, "general", "2", 1, "quartz failed", "fixture failure")
        publish(speech)
        assert words("quartz corrected") == words("quartz failed") == words("quartz fallback") == []
        assert words("quartz seed")
