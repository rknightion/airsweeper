"""Exercise the harvest writer, automatic search and version history without model files."""

import json
import sqlite3
import subprocess
from contextlib import closing

import numpy as np
import pytest

from airsweeper import (
    cli,
    listen_automatic,
    listen_conversations,
    listen_search,
    listen_store,
    listen_transcribe,
)
from tests import test_listen_search
from tests.test_web_conversations import API, _client

postgres = test_listen_search.postgres


@pytest.fixture
def automatic(tmp_path, monkeypatch):
    file = tmp_path / "speech.toml"
    file.write_text(f"""[speech]
python="python"
directory="weights"
version="general-v1"
batch_size=2
[speech.airband]
model="specialist"
version="special-v1"
endpoint="http://127.0.0.1:9999/transcribe"
[gpu]
lock="{tmp_path}/card"
""")
    path = tmp_path / "harvest.db"
    rows = []
    for i, mode in enumerate(["airband-am", "dmr", "military-am", "business-fm"]):
        name = f"{i}.mp3"
        (tmp_path / name).write_bytes(bytes([i]))
        rows.append(
            (
                "calls",
                {
                    "mode": mode,
                    "utc": f"2025-01-01T00:00:0{i}Z",
                    "frequency_hz": 120000000 + i,
                    "file": name,
                    "status": "audio",
                    "seconds": 32 if i == 1 else 2,
                    "encrypted": i == 3,
                },
            )
        )
    with listen_store.run(path, {}, "harvest") as (db, run):
        listen_store.write(db, run, tmp_path, rows)
    check_output = subprocess.check_output
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda cmd, **k: b"16000" if cmd[0] == "nvidia-smi" else check_output(cmd, **k),
    )
    monkeypatch.setattr(
        listen_transcribe, "_pcm", lambda b, r: np.full(r * (32 if b[0] == 1 else 2), b[0])
    )

    def decode(python, directory, samples):
        return [
            {"start": 0, "end": 1, "confidence": 0.8, "text": "orange" if a[0] != 2 else ""}
            for a in samples
        ]

    monkeypatch.setattr(listen_automatic, "decode_batch", decode)

    def request(endpoint, model, mp3):
        return {
            "text": "yellow",
            "language": "en",
            "segments": [
                {"text": "yellow", "start": 0, "end": 1, "avg_logprob": -0.1, "no_speech_prob": 0.2}
            ],
        }

    monkeypatch.setattr(listen_transcribe, "_request", request)
    return path, file, ["listen", "transcribe", "--database", str(path), "--config", str(file)]


def test_automatic_history_search_and_replacement(automatic, tmp_path, capsys):
    path, file, args = automatic
    assert cli.main(args) == 0
    with closing(listen_store._open(path)) as db:
        assert [
            tuple(row)
            for row in db.execute("select call,count(*) from automatic_transcripts group by call")
        ] == [(1, 2), (2, 1), (3, 2)]
        assert db.execute(
            "select quality from automatic_transcripts where call=1 and model='specialist'"
        ).fetchone()[0] == pytest.approx(0.8)
        assert (
            db.execute("select quality from automatic_transcripts where text is null").fetchone()[0]
            is None
        )
        assert (
            json.loads(
                db.execute("select segments from automatic_transcripts where call=2").fetchone()[0]
            )[1]["start"]
            == 28
        )
        text = db.execute("select text from automatic_document where call=1").fetchone()[0]
        assert text.startswith("automatic, may contain mistakes") and text.index(
            "yellow"
        ) < text.index("orange")
        for term in ("yellow", "orange"):
            assert sum(r["call"] == 1 for r in listen_conversations._search(db, term)) == 1
            with _client(tmp_path, conversation_database=path.name) as client:
                items = client.get(API, params={"words": term}).json()["items"]
                assert (
                    sum(part["transcript"] == text for item in items for part in item["parts"]) == 1
                )
        assert json.loads(next(listen_search._rows(db, "calls"))[10])["transcript"] == text
        file.write_text(file.read_text().replace("general-v1", "general-v2"))
        assert cli.main([*args, "--call", "1"]) == 0
        assert cli.main([*args, "--call", "1"]) == 0
        assert sorted(
            row[0] for row in db.execute("select version from automatic_transcripts where call=1")
        ) == ["general-v1", "general-v2", "special-v1"]
        db.execute("update calls set encrypted=1 where id=1")
        assert (
            db.execute("select count(*) from automatic_transcripts where call=1").fetchone()[0] == 0
        )
        assert db.execute("select count(*) from automatic_document where call=1").fetchone()[0] == 0
    out, err = capsys.readouterr()
    assert "orange" not in out + err and "yellow" not in out + err


def test_independent_retries_and_lock(automatic, monkeypatch):
    import fcntl

    path, file, args = automatic
    with (file.parent / "card").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert cli.main(args) == 1

    def timeout(endpoint, model, mp3):
        if mp3 == bytes([0]):
            raise TimeoutError
        return {"text": "spare", "segments": []}

    monkeypatch.setattr(listen_transcribe, "_request", timeout)
    for _ in range(3):
        assert cli.main(args) == 1
    assert cli.main(args) == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "select call,attempts from automatic_transcripts where failure='timeout'"
        ).fetchall() == [(1, 3)]
        assert (
            db.execute(
                "select count(*) from automatic_transcripts where failure is null and attempts=1"
            ).fetchone()[0]
            == 4
        )
        assert (
            "orange" in db.execute("select text from automatic_document where call=1").fetchone()[0]
        )
        monkeypatch.setattr(
            listen_transcribe, "_request", lambda *a: {"text": "fixed", "segments": []}
        )
        assert cli.main([*args, "--call", "1"]) == 0
        assert (
            "fixed" in db.execute("select text from automatic_document where call=1").fetchone()[0]
        )
    file.write_text(file.read_text().replace("127.0.0.1", "example.org"))
    assert cli.main(args) == 1


def test_search_replica_indexes_both_readings(postgres, automatic, tmp_path):
    pg, dsn = postgres
    path, _, args = automatic
    listen_search.initialise(pg)
    listen_search.sync(pg, path)
    assert cli.main(args) == 0
    listen_search.sync(pg, path)
    assert listen_search.sync(pg, path)[1:] == [0, 0]
    assert pg.execute("select count(*) from radio.document where part='transcript'").fetchone() == (
        3,
    )
    with _client(tmp_path, conversation_dsn_file=str(dsn)) as client:
        for word in ("yellow", "orange"):
            items = client.get(API, params={"words": word}).json()["items"]
            assert (
                sum(
                    "orange" in p["transcript"] and "yellow" in p["transcript"]
                    for item in items
                    for p in item["parts"]
                )
                == 1
            )


def test_watcher_waits_its_turn_then_releases_card(automatic, monkeypatch):
    import fcntl
    import threading

    path, file, args = automatic

    class EndPass(Exception):
        pass

    def finish(_):
        raise EndPass

    monkeypatch.setattr(listen_transcribe.time, "sleep", finish)
    with (file.parent / "card").open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        timer = threading.Timer(0.25, fcntl.flock, args=(owner, fcntl.LOCK_UN))
        timer.start()
        try:
            with pytest.raises(EndPass):
                cli.main([*args, "--watch"])
        finally:
            timer.join()
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("select count(*) from automatic_transcripts").fetchone() == (5,)
