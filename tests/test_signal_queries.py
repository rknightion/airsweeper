"""Signal queries through HTTP, with synthetic recordings and catalogue rows."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from airsweeper.catalogue import Analysis, Catalogue, Observed
from airsweeper.config import Config
from airsweeper.model import Candidate, Certainty, Evidence, Finding, Span
from airsweeper.naming import Named
from airsweeper.storage import Folder
from airsweeper.web import create_app
from tests.helpers import record

HZ = 200_000_000
PAGE_TOTAL = 5002


def _texts(visit: int) -> list[str]:
    return [f"fixture text {visit}/{line}" for line in range(6)]


def _seed_detail(folder: Folder, visits: int) -> None:
    folder.make()
    meta, reader = record(folder.recordings, [], 0.01, centre_hz=HZ, rate_hz=48_000)
    reader.close()
    start = datetime.fromisoformat(meta.start)
    candidate = Candidate(0, HZ - 500, HZ + 500, HZ, 20, 22, 1, (Span(0, 0.01),))
    named = Named("carrier", Certainty.MEASURED)
    db = Catalogue(folder.catalogue)
    try:
        for visit in range(1, visits + 1):
            recording = db.add_recording(
                replace(
                    meta,
                    name=f"fixture-{visit}",
                    start=(start + timedelta(seconds=visit)).isoformat(),
                ),
                0,
            )
            evidence = Evidence(
                "carrier", Certainty.MEASURED, facts={"level": visit}, content=tuple(_texts(visit))
            )
            heard = Observed(candidate, named, None, (Finding("fixture", 1, evidence),), True)
            db.store(recording, Analysis("fixture", 1, 1, -90, 0, 0, (), (heard,)))
    finally:
        db.close()


def _seed_list(folder: Folder) -> None:
    db = Catalogue(folder.catalogue)
    try:
        with db.transaction():
            db.db.executemany(
                "INSERT INTO signal(id, centre_hz, width_hz, type, certainty, first, last, visits,"
                " best_snr_db, disputed) VALUES (?, ?, 1000, 'fixture-main', 3, 'first', 'last', 4, 20, 0)",
                ((n, HZ + 1000 * n) for n in range(1, PAGE_TOTAL + 1)),
            )
            db.db.executemany(
                "INSERT INTO signal_type VALUES (?, ?, ?, ?, 'last')",
                (
                    (n, kind, certainty, visits)
                    for n in range(1, PAGE_TOTAL + 1)
                    for kind, certainty, visits in (
                        ("fixture-main", 3, 4),
                        ("fixture-z", 3, 3),
                        ("fixture-a", 2, 2),
                    )
                ),
            )
    finally:
        db.close()


@pytest.fixture
def sql_trace(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    statements: list[str] = []
    connect = Catalogue.__init__

    def traced(catalogue: Catalogue, path: Path, readonly: bool = False) -> None:
        connect(catalogue, path, readonly)
        if readonly:
            catalogue.db.set_trace_callback(statements.append)

    monkeypatch.setattr(Catalogue, "__init__", traced)
    return statements


def _plan(db: Catalogue, sql: str, values: tuple[int, ...] = ()) -> list[str]:
    return [row["detail"] for row in db.rows(f"EXPLAIN QUERY PLAN {sql}", values)]


def test_signal_detail_keeps_all_returned_text(tmp_path: Path, sql_trace: list[str]) -> None:
    folder = Folder(tmp_path)
    _seed_detail(folder, 201)
    with TestClient(create_app(folder, Config()), base_url="http://localhost") as client:
        answer = client.get("/api/signals/1")
    assert answer.status_code == 200
    observations = answer.json()["observations"]
    visits = list(range(201, 1, -1))
    assert [o["recording_name"] for o in observations] == [f"fixture-{v}" for v in visits]
    assert [o["content"] for o in observations] == [_texts(v) for v in visits], (
        "some observations lost stored text"
    )
    assert [o["evidence"][0]["facts"] for o in observations] == [{"level": v} for v in visits]

    returned = {o["id"] for o in observations}
    db = Catalogue(folder.catalogue, readonly=True)
    try:
        for table, count in (("content", 1200), ("evidence", 200)):
            (lookup,) = [sql for sql in sql_trace if f" FROM {table} " in sql]
            rows = db.rows(lookup)
            assert len(rows) == count
            assert {r["observation"] for r in rows} == returned
            assert any(
                f"SEARCH {table} " in p and f"{table}_observation" in p for p in _plan(db, lookup)
            )
    finally:
        db.close()


def test_signal_content_migration_preserves_rows_and_indexes_cascades(tmp_path: Path) -> None:
    folder = Folder(tmp_path)
    _seed_detail(folder, 2)
    db = Catalogue(folder.catalogue)
    try:
        db.db.execute("DROP INDEX IF EXISTS content_observation")
        db.db.execute("PRAGMA user_version=3")
        before = [tuple(row) for row in db.rows("SELECT * FROM content ORDER BY rowid")]
    finally:
        db.close()

    with TestClient(create_app(folder, Config()), base_url="http://localhost") as client:
        old = client.get("/api/signals/1")
        assert old.status_code == 200
        assert [o["content"] for o in old.json()["observations"]] == [_texts(2), _texts(1)]
        readonly = Catalogue(folder.catalogue, readonly=True)
        try:
            assert readonly.rows("PRAGMA user_version")[0][0] == 3
        finally:
            readonly.close()

        migrated = Catalogue(folder.catalogue)
        try:
            assert migrated.rows("PRAGMA user_version")[0][0] == 4
            assert [
                tuple(row) for row in migrated.rows("SELECT * FROM content ORDER BY rowid")
            ] == before
            delete = _plan(migrated, "DELETE FROM observation WHERE recording = ?", (1,))
            assert any("SEARCH content " in p and "content_observation" in p for p in delete)
        finally:
            migrated.close()
        assert client.get("/api/signals/1").json() == old.json()

        reopened = Catalogue(folder.catalogue)
        try:
            reopened.store(1, Analysis("fixture", 1, 1, -90, 0, 0, (), ()))
            assert [
                row["text"] for row in reopened.rows("SELECT * FROM content ORDER BY rowid")
            ] == _texts(2)
        finally:
            reopened.close()
        assert [o["content"] for o in client.get("/api/signals/1").json()["observations"]] == [
            _texts(2)
        ]


def test_signal_without_observations(tmp_path: Path, sql_trace: list[str]) -> None:
    folder = Folder(tmp_path)
    db = Catalogue(folder.catalogue)
    try:
        db.db.execute(
            "INSERT INTO signal(centre_hz, width_hz, certainty, first, last, visits, best_snr_db, disputed)"
            " VALUES (?, 1000, 0, 'first', 'last', 0, 20, 0)",
            (HZ,),
        )
    finally:
        db.close()
    with TestClient(create_app(folder, Config()), base_url="http://localhost") as client:
        answer = client.get("/api/signals/1")
    assert answer.status_code == 200
    assert answer.json()["observations"] == []
    assert not any(" FROM evidence " in sql or " FROM content " in sql for sql in sql_trace)


def test_signals_look_up_types_for_the_page_only(tmp_path: Path, sql_trace: list[str]) -> None:
    folder = Folder(tmp_path)
    _seed_list(folder)
    db = Catalogue(folder.catalogue, readonly=True)
    try:
        with TestClient(create_app(folder, Config()), base_url="http://localhost") as client:
            for limit, offset in ((60, 1), (500, 1), (5000, 1), (60, PAGE_TOTAL)):
                sql_trace.clear()
                answer = client.get("/api/signals", params={"limit": limit, "offset": offset})
                assert answer.status_code == 200
                expected_ids = list(range(offset + 1, min(offset + limit, PAGE_TOTAL) + 1))
                made = answer.json()
                assert made["total"] == PAGE_TOTAL
                assert [s["id"] for s in made["signals"]] == expected_ids
                for signal in made["signals"]:
                    assert [
                        (other["type"]["id"], other["certainty"], other["visits"])
                        for other in signal["also"]
                    ] == [("fixture-z", "decoded", 3), ("fixture-a", "measured", 2)]

                lookups = [sql for sql in sql_trace if " FROM signal_type" in sql]
                if not expected_ids:
                    assert lookups == []
                else:
                    (lookup,) = lookups
                    assert {row["signal"] for row in db.rows(lookup)} == set(expected_ids)
                    assert any("SEARCH signal_type " in p for p in _plan(db, lookup))
    finally:
        db.close()
