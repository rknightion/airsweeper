"""Private search sync against a disposable server. All inputs are invented."""

import importlib
import json
import os
import subprocess
import time

import pytest

from airsweeper import cli, listen_embed, listen_search, listen_store


def test_filter_and_permissions(tmp_path):
    assert listen_embed.prose("Please remember the spare batteries.")
    for value in (
        "driver 123 is on the way",
        "new!",
        "Store this CALL in the file",
        "<tag>text</tag>",
        "here is the new road A23",
        "BAD DATA INFO CALL",
    ):
        assert not listen_embed.prose(value)
    settings = tmp_path / "config"
    settings.write_text("private")
    settings.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        listen_search.private(settings)


@pytest.fixture
def postgres(tmp_path):
    if os.getenv("TEST_PARADEDB") != "1":
        pytest.skip("set TEST_PARADEDB=1 with Docker and the search extra")

    def docker(*args):
        return subprocess.check_output(["docker", *args], timeout=120, text=True).strip()

    container = docker(
        "run",
        "-d",
        "--rm",
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        "-p",
        "127.0.0.1::5432",
        "paradedb/paradedb:18-v0.28.0",
    )
    try:
        port = int(docker("port", container, "5432/tcp").split(":")[-1])
        dsn = tmp_path / "local"
        dsn.write_text(f"host=127.0.0.1 port={port} user=postgres dbname=postgres")
        dsn.chmod(0o600)
        pg = importlib.import_module("psycopg")
        for _ in range(100):
            try:
                conn = pg.connect(dsn.read_text(), connect_timeout=3, autocommit=True)
                break
            except pg.OperationalError:
                time.sleep(0.5)
        else:
            pytest.fail("test database did not start")
        with conn:
            for name in ("vector", "pg_search", "postgis"):
                conn.execute("CREATE EXTENSION IF NOT EXISTS " + name)
            conn.execute("CREATE SCHEMA radio")
            yield conn, dsn
    finally:
        docker("rm", "-f", container)


def test_search_sync(postgres, tmp_path, monkeypatch, capsys):
    pg, dsn = postgres
    paths = [tmp_path / "a.db", tmp_path / "b.db"]
    args = ["listen", "sync", "--dsn-file", str(dsn)]
    for path in paths:
        args.extend(["--database", str(path)])
        with listen_store.run(path, {}) as (db, r):
            row = {
                "mode": "example",
                "utc": "2025-01-01T00:00:00Z",
                "frequency_hz": 100000,
                "sample_offset": 10,
            }
            data = dict(
                row,
                passed=True,
                check="test",
                decoded={"text": "Please remember the spare batteries."},
                parties=[
                    {"scheme": "sensor", "value": v, "role": "device"} for v in ("001", "002")
                ],
                measurements=[
                    {
                        "name": "heat",
                        "value": 15,
                        "unit": "K",
                        "party": {"scheme": "sensor", "value": "002"},
                    }
                ],
                decoder_version="test-reader",
                level_db=-44,
                width_hz=6000,
            )
            listen_store.insert(
                db,
                r,
                tmp_path,
                [
                    ("observations", row),
                    ("messages", data),
                    (
                        "positions",
                        dict(
                            row,
                            passed=True,
                            check="test",
                            latitude=0,
                            longitude=0,
                            decoded={"text": "Please skip this position text."},
                        ),
                    ),
                    ("calls", dict(row, status="audio", file="audio.mp3")),
                ],
                {"path": path.stem, "uid": path.stem},
            )
    listen_search.initialise(pg)
    for path in paths:
        listen_search.sync(pg, path)
    assert (
        pg.execute("select count(*) from radio.document where text @@@ 'batteries'").fetchone()[0]
        == 2
    )
    assert (
        pg.execute("select count(*) from radio.position where ST_X(geog::geometry)=0").fetchone()[0]
        == 2
    )
    assert pg.execute("select count(*) from radio.conversation_parts").fetchone() == (2,)
    assert pg.execute("select count(*) from radio.event_party").fetchone()[0] == 4
    assert (
        pg.execute("""select count(*) from radio.measurement m join radio.party p on m.party_id=p.id join radio.event e on e.id=m.event_id join radio.decoder d on e.decoder_id=d.id
       where p.value='002' and m.unit='K' and m.value=15 and e.level_db=-44 and e.sample_start=10 and e.bandwidth_hz=6000 and d.version='test-reader'""").fetchone()[
            0
        ]
        == 2
    )
    assert cli.main(args) == 0
    assert "written 0 skipped 4" in capsys.readouterr().out
    # Change the first source, simulate an interrupted copy and then retry.
    with listen_store.run(paths[0], {}) as (db, r), db:
        db.execute("delete from messages")
        db.execute("update calls set status='new'")
    old = listen_search._rows

    def broken(db, table):
        if table == "observations":
            raise ValueError("private marker")
        yield from old(db, table)

    with monkeypatch.context() as m:
        m.setattr(listen_search, "_rows", broken)
        assert cli.main(args) == 1
        assert "private marker" not in capsys.readouterr().err
    assert pg.execute("select count(*) from radio.document").fetchone()[0] == 4
    settings = tmp_path / "settings"
    settings.write_text(
        json.dumps(
            {
                "model": "example",
                "encoding": "cl100k_base",
                "address": "http://localhost",
                "dimensions": 1024,
                "price_per_million": "0.1",
                "tokens_per_day": 100,
            }
        )
    )
    settings.chmod(0o600)
    cmd = ["listen", "embed", "--dsn-file", str(dsn), "--settings", str(settings)]
    sent = []

    def respond(settings, values):
        sent.extend(values)
        return [[1] + [0] * 1023 for _ in values]

    monkeypatch.setattr(listen_embed, "request", respond)
    assert cli.main(cmd) == 0
    assert not sent
    original = settings.read_text()
    settings.write_text(json.dumps(dict(json.loads(original), tokens_per_day=1)))
    assert cli.main([*cmd, "--execute"]) == 0
    assert not sent
    assert pg.execute("select count(*) from radio.budget").fetchone()[0] == 0
    sequence = "SELECT last_value FROM radio.embedding_model_id_seq"
    allocated = pg.execute(sequence).fetchone()
    settings.write_text(original)
    for _ in range(2):
        assert cli.main([*cmd, "--execute"]) == 0
    assert pg.execute(sequence).fetchone() == allocated
    assert sent == ["Please remember the spare batteries."]
    assert pg.execute("select vector_dims(vec) from radio.embedding").fetchone() == (1024,)
    assert pg.execute("select count(*) from radio.embedding").fetchone()[0] == 1
    assert cli.main(args) == 0
    assert pg.execute("select count(*) from radio.position").fetchone()[0] == 1
    assert pg.execute("select count(*) from radio.call where status='new'").fetchone()[0] == 1
    paths[1].rename(tmp_path / "old")
    with listen_store.run(paths[1], {}):
        pass
    assert cli.main(args) == 0
    assert pg.execute("select count(*) from radio.document").fetchone()[0] == 0
    assert pg.execute("select count(*) from radio.conversation_parts").fetchone() == (1,)
    assert pg.execute("select count(*) from radio.signal_shape").fetchone()[0] == 1
    for table in ("party", "event_party", "measurement", "embedding"):
        assert pg.execute("select count(*) from radio." + table).fetchone()[0] == 0


def test_existing_empty_schema(postgres):
    pg, _ = postgres
    pg.execute("SET search_path=radio,public")
    pg.execute(listen_search._sql("search"), prepare=False)
    pg.execute(listen_search._sql("indexes"), prepare=False)
    for _ in range(2):
        listen_search.initialise(pg)
    assert pg.execute("select version from radio.search_version").fetchone() == (1,)


def test_embedding_endpoint():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    requests = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers["Example"], body))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {"data": [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]}]}
                ).encode()
            )

    with HTTPServer(("127.0.0.1", 0), Endpoint) as server:
        server.timeout = 5
        worker = Thread(target=server.handle_request)
        worker.start()
        try:
            settings = {
                "address": f"http://127.0.0.1:{server.server_port}/v1",
                "model": "example",
                "dimensions": 2,
                "headers": {"Example": "ok"},
            }
            texts = ["Please remember the batteries.", "Please start the second test."]
            assert listen_embed.request(settings, texts) == [[1, 0], [0, 1]]
        finally:
            worker.join(timeout=8)
    assert requests == [
        ("/v1/embeddings", "ok", {"input": texts, "model": "example", "dimensions": 2})
    ]


def test_shared_source_repair(postgres, tmp_path):
    pg, dsn = postgres
    paths = [tmp_path / "one.db", tmp_path / "two.db"]
    args = ["listen", "sync", "--dsn-file", str(dsn)]
    for path in paths:
        args.extend(["--database", str(path)])
        with listen_store.run(path, {}) as (db, run):
            row = {
                "mode": "example",
                "utc": "2025-01-01T00:00:00Z",
                "frequency_hz": 100000,
                "sample_offset": 10,
                "passed": True,
                "check": "test",
                "decoded": {"text": path.stem},
            }
            listen_store.insert(db, run, tmp_path, [("messages", row)], {"path": "common"})
    assert cli.main(args) == 0
    assert pg.execute("select text from radio.document").fetchall() == [("two",)]
    with listen_store.run(paths[1], {}) as (db, _), db:
        db.execute("DELETE FROM messages")
    assert cli.main(args) == 0
    assert pg.execute("select text from radio.document").fetchall() == [("one",)]
    listen_search.initialise(pg)
    assert listen_search.sync(pg, paths[0]) == [1, 0, 0]


def test_position_columns(postgres, tmp_path):
    pg, _ = postgres
    path = tmp_path / "fix.db"
    with listen_store.run(path, {}) as (db, run):
        item = {
            "mode": "example",
            "utc": "2025-01-01T00:00:00Z",
            "frequency_hz": 100000,
            "latitude": 0,
            "longitude": 0,
            "passed": True,
            "check": "test",
            "decoded": {"altitude": 123, "speed": 45, "course": 270},
        }
        listen_store.insert(db, run, tmp_path, [("positions", item)], {"path": "common"})
    listen_search.initialise(pg)
    listen_search.sync(pg, path)
    assert pg.execute("select altitude_m,speed_kmh,course_deg from radio.position").fetchall() == [
        (123, 45, 270)
    ]


def test_dmr_colour(postgres, tmp_path):
    pg, _ = postgres
    path = tmp_path / "calls.db"
    examples = [
        ("DMR", "CC 1"),
        ("dmr", "CC 15"),
        ("DMR", "CC 16"),
        ("P25", "NAC 1"),
        ("NXDN", "RAN 1"),
        ("P25", "CC 2"),
    ]
    with listen_store.run(path, {}) as (db, run):
        calls = [
            (
                "calls",
                {
                    "mode": mode,
                    "code": code,
                    "utc": "2025-01-01T00:00:00Z",
                    "frequency_hz": 100000 + i,
                    "status": "audio",
                    "file": "audio.mp3",
                },
            )
            for i, (mode, code) in enumerate(examples)
        ]
        listen_store.insert(db, run, tmp_path, calls, {"path": "sample", "uid": "sample"})
    listen_search.initialise(pg)
    listen_search.sync(pg, path)
    assert pg.execute("select colour from radio.call order by colour").fetchall() == [
        (1,),
        (15,),
        (None,),
        (None,),
        (None,),
        (None,),
    ]


def test_web_conversation_search(postgres, tmp_path):
    from tests.test_web_conversations import API, _client, _store

    pg, dsn = postgres
    path = _store(tmp_path)
    listen_search.initialise(pg)
    listen_search.sync(pg, path)
    pg.execute("""INSERT INTO radio.document(event_id,part,t,freq_hz,protocol_id,text,text_hash)
        SELECT id,'transcript',t,freq_hz,protocol_id,'Hello',uid FROM radio.event
        WHERE kind='call' AND fields->>'source'='beta'""")
    with _client(tmp_path, conversation_dsn_file=str(dsn)) as client:
        response = client.get(
            API, params={"words": "blue", "radio": "alpha", "group": "42", "type": "dmr"}
        )
        assert response.status_code == 200
        [item] = response.json()["items"]
        assert [p["speaker"] for p in item["parts"]] == ["alpha", "beta"]
        assert [m["text"] for m in item["messages"]] == ["<img src=x> blue"]
        assert client.get(API, params={"words": "hello", "from": "2025-01-01T09:00"}).json()[
            "items"
        ] == [item]
        assert not any(p["playable"] for p in item["parts"])


def test_web_conversation_message_match(postgres, tmp_path):
    from tests.test_web_conversation_message_match import (
        TRANSCRIPT,
        check_message_matches,
        message_store,
    )
    from tests.test_web_conversations import _client

    pg, dsn = postgres
    path = message_store(tmp_path)
    listen_search.initialise(pg)
    listen_search.sync(pg, path)
    pg.execute(
        """INSERT INTO radio.document(event_id,part,t,freq_hz,protocol_id,text,text_hash)
        SELECT id,'transcript',t,freq_hz,protocol_id,%s,uid FROM radio.event
        WHERE kind='call' AND fields->>'source'='beta'""",
        (TRANSCRIPT,),
    )
    with _client(tmp_path, conversation_dsn_file=str(dsn)) as client:
        check_message_matches(client)
