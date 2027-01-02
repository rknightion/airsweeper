"""Migration and readiness through separate loader, editor and reader roles."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from airsweeper import cli, listen_search
from airsweeper.config import load
from airsweeper.viewer import jobs, migrate, worker
from airsweeper.viewer.db import Database
from airsweeper.viewer.settings import resolve
from tests.viewer import data
from tests.viewer.data import servers
from tests.viewer.test_edits import World, change, world
from tests.viewer.test_refresh import catch_up, get, remove
from tests.viewer.test_refresh import load as load_recording
from tests.viewer.test_trunked import ask as ask_trunked

pytest_plugins = ["tests.test_listen_search"]
__all__ = ["world"]

# The checksum recorded by releases before the copy-mark audio migration.
_SHIPPED_COPY_MARKS = "72261bb62f45531094e23297ca60277a3f758c1a42df9364257f62492ea26ca0"


@pytest.fixture
def earlier(world: World) -> World:
    """The tracked layout and queue before the last-load migration."""
    pg = world.pg
    pg.execute("DROP TABLE radio.harvest_pass")
    pg.execute("ALTER TABLE radio.harvest_job DROP COLUMN last_loaded")
    pg.execute("DELETE FROM radio.migration WHERE name='0105_last-loaded'")
    owner = world.folder / "upgrade.dsn"
    owner.write_text(servers.reader(pg, (world.folder / "local").read_text()))
    owner.chmod(0o600)
    pg.execute(f"ALTER TABLE radio.harvest_job OWNER TO {servers.READER}")
    pg.execute(f"GRANT INSERT ON radio.migration TO {servers.READER}")
    world.config.write_text(
        world.config.read_text() + "upgrade_dsn_file='upgrade.dsn'\nupgrade_volume='.'\n"
    )
    return world


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("space", None),
        ("offline", "manual upgrade required"),
        ("owner", None),
        ("checksum", "migration checksum mismatch"),
        ("unknown", "unknown migration"),
        ("partial", None),
    ],
)
def test_upgrade_refuses_unsafe_start(
    earlier: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
    reason: str | None,
) -> None:
    pg = earlier.pg
    if fault == "space":
        almost_full = shutil.disk_usage(earlier.folder)._replace(free=1)
        monkeypatch.setattr(shutil, "disk_usage", lambda volume: almost_full)
    elif fault == "offline":
        folder = shutil.copytree(migrate._FOLDER, earlier.folder / "sql")
        monkeypatch.setattr(migrate, "_FOLDER", folder)
        (folder / "radio" / "9999_offline.sql").write_text("CREATE TABLE radio.offline(id int)")
    elif fault == "partial":
        pg.execute("ALTER TABLE viewer_derived.loaded DROP COLUMN recording CASCADE")
    elif fault == "owner":
        (earlier.folder / "upgrade.dsn").write_text((earlier.folder / "local").read_text())
    elif fault == "unknown":
        pg.execute("UPDATE viewer.migration SET name='9999_invented' WHERE name='0004_edits'")
    else:
        pg.execute("UPDATE viewer.migration SET checksum=repeat('0',64) WHERE name='0004_edits'")
    earlier.settings = resolve(load(earlier.config).viewer, earlier.folder)
    client = earlier.browser()
    assert _settled(client) == "upgrade_failed"
    response = client.get("/readyz")
    assert response.status_code == 503
    assert "9999_invented" not in caplog.text + response.text
    if reason:
        assert reason not in response.text
        assert reason in caplog.messages, "missing safe upgrade reason"
    assert (
        pg.execute("SELECT name FROM radio.migration WHERE name='0105_last-loaded'").fetchall()
        == []
    )
    assert pg.execute("SELECT to_regclass('radio.offline')").fetchone() == (None,)


def test_upgrade_rejects_conflicting_column(earlier: World) -> None:
    pg = earlier.pg
    pg.execute("ALTER TABLE radio.harvest_job ADD COLUMN last_loaded text")
    earlier.settings = resolve(load(earlier.config).viewer, earlier.folder)
    assert _settled(earlier.browser()) == "upgrade_failed", "accepted incompatible queue column"
    assert (
        pg.execute("SELECT name FROM radio.migration WHERE name='0105_last-loaded'").fetchall()
        == []
    )
    with pytest.raises(ValueError, match="last_loaded"):
        listen_search.initialise(pg)


def test_upgrade_blocks_edits_until_verified(earlier: World) -> None:
    pg = earlier.pg
    # A current ledger alone must not open the gate.
    listen_search.initialise(pg)
    earlier.settings = resolve(load(earlier.config).viewer, earlier.folder)
    body = {"kind": "name", "subject": "sensor::EX-101", "value": "Example"}
    with pg.transaction():
        pg.execute("SELECT pg_advisory_xact_lock(119323301)")
        waiting = earlier.browser()
        assert waiting.get("/readyz").json()["error"]["code"] == "upgrading"
        assert waiting.post("/api/v1/changes", json=body).status_code == 503
    assert _settled(waiting) == "ready"
    (earlier.folder / "upgrade.dsn").write_text((earlier.folder / "local").read_text())
    failed = earlier.browser()
    assert _settled(failed) == "upgrade_failed"
    assert failed.post("/api/v1/changes", json=body).status_code == 503
    assert pg.execute("SELECT count(*) FROM viewer.change_set").fetchone() == (0,)
    assert waiting.post("/api/v1/changes", json=body).status_code == 200


def _remove_shapes(world: World) -> None:
    world.pg.execute("""ALTER TABLE viewer_derived.unknown_signal DROP COLUMN occupied_hz, DROP COLUMN line_hz;
        DELETE FROM viewer_derived.migration WHERE name='0108_unknown-shape'""")


def test_upgrade_starts_worker(earlier: World) -> None:
    """The real viewer command must still launch its limited worker after upgrading."""
    pg = earlier.pg
    _remove_shapes(earlier)
    pg.execute("INSERT INTO viewer.job(kind,spec,cancel) VALUES('edit','{}',true)")
    # Pass the existing editor file in the configuration. The helper's edit
    # argument would run a manual migration before starting the command.
    more = "edit_dsn_file='edit.dsn'\nupgrade_dsn_file='upgrade.dsn'\nupgrade_volume='.'\n"
    with servers.viewer(earlier.folder, earlier.settings.read_dsn, more):
        assert pg.execute("SELECT last_loaded FROM radio.harvest_job").fetchall() == []
        assert (
            pg.execute("SELECT occupied_hz,line_hz FROM viewer_derived.unknown_signal").fetchall()
            == []
        )
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if pg.execute("SELECT state FROM viewer.job WHERE kind='edit'").fetchone() == (
                "cancelled",
            ):
                return
            time.sleep(0.1)
        pytest.fail("worker did not process the cancellation after upgrading")


def test_upgrade_on_start(earlier: World, caplog: pytest.LogCaptureFixture) -> None:
    """Two viewers starting together with work pending for both owners."""
    world = earlier
    pg = world.pg
    _remove_shapes(world)
    assert world.browser().get("/readyz").status_code == 503
    world.settings = resolve(load(world.config).viewer, world.folder)
    # Interrupt between DDL and its ledger entry. Neither may survive.
    pg.execute("""CREATE FUNCTION radio.interrupt() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'invented interruption'; END $$;
        CREATE TRIGGER interrupt BEFORE INSERT ON radio.migration
        FOR EACH ROW EXECUTE FUNCTION radio.interrupt()""")
    failed = world.browser()
    assert failed.get("/healthz").status_code == 200
    assert _settled(failed) == "upgrade_failed"
    assert "invented interruption" not in caplog.text + failed.get("/readyz").text
    assert "RaiseException" not in caplog.text
    assert pg.execute("""SELECT count(*) FROM information_schema.columns WHERE table_schema='radio'
        AND table_name='harvest_job' AND column_name='last_loaded'""").fetchone() == (0,)
    pg.execute("DROP TRIGGER interrupt ON radio.migration")
    # Hold the same transaction lock a loader would take until both starts overlap.
    with pg.transaction():
        pg.execute("SELECT pg_advisory_xact_lock(119323301)")
        viewers = [world.browser(), world.browser()]
        for client in viewers:
            assert client.get("/healthz").status_code == 200
            assert client.get("/readyz").json()["error"]["code"] == "upgrading"
    for client in viewers:
        assert _settled(client) == "ready"
        assert client.get("/api/v1/changes").status_code == 200
    assert pg.execute("SELECT last_loaded FROM radio.harvest_job").fetchall() == []
    assert pg.execute(
        "SELECT name FROM radio.migration WHERE name='0105_last-loaded'"
    ).fetchall() == [("0105_last-loaded",)]
    assert (
        pg.execute("SELECT occupied_hz,line_hz FROM viewer_derived.unknown_signal").fetchall() == []
    )
    assert pg.execute(
        "SELECT name FROM viewer_derived.migration WHERE name='0108_unknown-shape'"
    ).fetchall() == [("0108_unknown-shape",)]


def test_upgrade_splits_writer_transactions(
    earlier: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pg = earlier.pg
    folder = shutil.copytree(migrate._FOLDER, earlier.folder / "sql")
    monkeypatch.setattr(migrate, "_FOLDER", folder)
    name = "9999_fixture"
    body = b"ALTER TABLE viewer_derived.unknown_signal ADD COLUMN fixture_shape real"
    checksum = hashlib.sha256(body).hexdigest()
    (folder / "derived" / f"{name}.sql").write_bytes(body)
    monkeypatch.setitem(migrate._ONLINE, "derived", {name: checksum})
    earlier.settings = resolve(load(earlier.config).viewer, earlier.folder)
    pg.execute("""CREATE FUNCTION viewer_derived.interrupt() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'invented interruption'; END $$;
        CREATE TRIGGER interrupt AFTER INSERT ON viewer_derived.migration
        FOR EACH ROW EXECUTE FUNCTION viewer_derived.interrupt()""")
    blocked = earlier.browser()
    assert _settled(blocked) == "upgrade_failed"
    assert blocked.get("/api/v1/changes").status_code == 503
    assert pg.execute(
        "SELECT name FROM radio.migration WHERE name='0105_last-loaded'"
    ).fetchone() == ("0105_last-loaded",), "radio phase did not commit before editor phase"
    ledger = "SELECT checksum FROM viewer_derived.migration WHERE name=%s"
    assert pg.execute(ledger, (name,)).fetchone() is None
    assert pg.execute("""SELECT count(*) FROM information_schema.columns
        WHERE table_schema='viewer_derived' AND table_name='unknown_signal'
        AND column_name='fixture_shape'""").fetchone() == (0,)
    pg.execute("DROP TRIGGER interrupt ON viewer_derived.migration")
    client = earlier.browser()
    assert _settled(client) == "ready"
    assert client.get("/api/v1/changes").status_code == 200
    assert pg.execute(ledger, (name,)).fetchone() == (checksum,)


def test_upgrade_refreshes_stored_directions(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Start on the 0108 schema with projections still marked current by an earlier worker."""
    migration = "0109_refresh-directories"
    prior = shutil.copytree(
        migrate._FOLDER, tmp_path / "prior", ignore=shutil.ignore_patterns(migration + ".sql")
    )
    start = datetime(2025, 1, 1, tzinfo=UTC)
    span = {"from": start.isoformat(), "to": (start + timedelta(hours=1)).isoformat()}
    kept = data.Recording("upgrade-directories", "EX-Equipment", start, data.TRUNKED)
    kept.heard("ysf", 1, decoded={"type": "example"}, parties=[
        {"scheme": "ysf-radio", "value": "EX-A", "role": "source_id"},
        {"scheme": "ysf-radio", "value": "EX-B", "role": "destination_id"},
    ])  # fmt: skip
    kept.heard("dpmr-data", 2, decoded={"type": "example"})
    kept.heard("dab", 3, decoded={"ensemble_label": "Example Beacon"})
    kept.add("observations", "unknown", 4, snr_db=25.0, duration_s=0.5)
    gone = data.Recording("upgrade-gone", "EX-Equipment", start, data.TRUNKED)
    gone.heard("example", 10, decoded={"type": "example"}, parties=[
        {"scheme": "example", "value": "EX-Old-A", "role": "sender"},
        {"scheme": "example", "value": "EX-Old-B", "role": "receiver"},
    ])  # fmt: skip
    recording, deleted = (UUID(made.source["uid"][:32]) for made in (kept, gone))
    direct = {"parties", "trunked", "search"}

    with monkeypatch.context() as old:
        old.setattr(migrate, "_FOLDER", prior)
        world: World = request.getfixturevalue("world")
        pg = world.pg
        load_recording(world, kept)
        load_recording(world, gone)
        old_client = world.browser()
        change(old_client, "name", "Example sender", subject="ysf-radio::EX-A")
        catch_up(world)
        assert get(old_client, "pairs", **span, identity="ysf-radio::EX-A")["pairs"]
        # Recreate the old projection results without changing the loader's real stamps or items.
        assert (
            pg.execute(
                """UPDATE viewer_derived.met_hour
            SET directed=0,sent_first=NULL,sent_last=NULL WHERE recording=%s AND directed>0""",
                (recording,),
            ).rowcount
            == 1
        )
        for table in ("trunked_hour", "trunked_total", "search_item"):
            assert (
                pg.execute(
                    f"DELETE FROM viewer_derived.{table} WHERE recording=%s", (recording,)
                ).rowcount
                > 0
            )
        pg.execute(
            """UPDATE viewer_derived.loaded SET failed=stamp,retry=now()+interval '1 day'
            WHERE recording=%s AND step='trunked'""",
            (recording,),
        )
        old_pairs = get(old_client, "pairs", **span, identity="ysf-radio::EX-A")
        assert not old_pairs["pairs"] and not old_pairs["loading"]
        assert _settled(old_client) == "ready"
        remove(world, gone.name)

    def stamps() -> dict:
        rows = pg.execute(
            "SELECT recording,step,stamp,failed,retry,at,clips FROM viewer_derived.loaded"
        )
        return {(rec, step): state for rec, step, *state in rows}

    before = stamps()
    assert all(before[recording, step][0] is not None for step in direct)
    assert (deleted, "parties") in before
    assert pg.execute(
        "SELECT 1 FROM viewer_derived.migration WHERE name='0108_unknown-shape'"
    ).fetchone()
    assert (
        pg.execute("SELECT 1 FROM viewer_derived.migration WHERE name=%s", (migration,)).fetchone()
        is None
    )
    edits = world.edits()

    owner = world.folder / "upgrade.dsn"
    owner.write_text(servers.reader(pg, (world.folder / "local").read_text()))
    owner.chmod(0o600)
    assert pg.execute(
        "SELECT has_table_privilege(%s,'viewer_derived.loaded','UPDATE')", (servers.READER,)
    ).fetchone() == (False,)
    world.config.write_text(
        world.config.read_text() + "upgrade_dsn_file='upgrade.dsn'\nupgrade_volume='.'\n"
    )
    world.settings = resolve(load(world.config).viewer, world.folder)
    client = world.browser()
    assert _settled(client) == "ready"

    after = stamps()
    assert after[recording, "parties"][0] is None, (
        "Startup left a current stamp on stale directed pairs"
    )
    assert after.keys() == before.keys(), "Startup must retain removed recording bookkeeping"
    for key, state in before.items():
        assert after[key] == ([None, None, None, *state[3:]] if key[1] in direct else state)
    waiting = get(client, "pairs", **span, identity="ysf-radio::EX-A")
    assert not waiting["pairs"] and waiting["loading"], "Startup must not rebuild projected rows"
    assert pg.execute(
        "SELECT 1 FROM viewer_derived.migration WHERE name=%s", (migration,)
    ).fetchone() == (1,)

    catch_up(world)
    [pair] = get(client, "pairs", **span, identity="ysf-radio::EX-A")["pairs"]
    assert (pair["from"]["name"], pair["to"]["id"], pair["events"]) == (
        "Example sender",
        "ysf-radio::EX-B",
        1,
    )
    [channel] = ask_trunked(client, "summary", **span, view="channels", system="dPMR")["rows"]
    assert channel["freq_hz"] == data.TRUNKED and channel["frames"] == 1
    search = client.get("/api/v1/search", params={"q": 'kind:frame place:"Example Beacon"'})
    assert search.status_code == 200, search.text
    assert [item["type"] for item in search.json()["items"]] == ["dab"]
    settled = stamps()
    for step in ("receptions", "text-coverage", "devices-v5", "viewer-days", "trunked-totals-v2"):
        assert settled[recording, step][3] > before[recording, step][3], step
    assert settled[recording, "unknown"] == before[recording, "unknown"]
    assert not any(rec == deleted for rec, _ in settled)
    assert (
        pg.execute(
            "SELECT 1 FROM viewer_derived.met_hour WHERE recording=%s", (deleted,)
        ).fetchone()
        is None
    )
    assert world.edits() == edits


def _legacy_scoped_copy(pg: Any, start: datetime) -> None:
    """Insert a pre-0107 search copy: talkgroups carry old party_network values."""
    pg.execute("INSERT INTO radio.protocol(name,family) VALUES('dmr','dmr') ON CONFLICT DO NOTHING")
    pg.execute(
        "INSERT INTO radio.decoder(name,version) VALUES('example-dmr','1') ON CONFLICT DO NOTHING"
    )
    protocol = pg.execute("SELECT id FROM radio.protocol WHERE name='dmr'").fetchone()[0]
    decoder = pg.execute(
        "SELECT id FROM radio.decoder WHERE name='example-dmr' AND version='1'"
    ).fetchone()[0]
    uid = hashlib.sha256(b"upgrade-scoped-recording").hexdigest()[:32]
    recording = pg.execute(
        """INSERT INTO radio.recording(uid,path,radio,start,seconds,centre_hz,rate)
        VALUES(%s,'/invented/upgrade-scoped.iq','EX-Receiver-1',%s,60,450000000,2400000)
        RETURNING id""",
        (uid, start),
    ).fetchone()[0]

    def event(second: int, freq: int, fields: dict) -> tuple[int, datetime, str]:
        when = start + timedelta(seconds=second)
        key = hashlib.sha256(f"upgrade-scoped-event-{second}".encode()).hexdigest()
        event_id = pg.execute(
            """INSERT INTO radio.hot_event(id,t,freq_hz,uid,recording_id,protocol_id,decoder_id,
                kind,checked,encrypted,fields,event_key_bytes)
            VALUES(nextval('radio.event_id_seq'),%s,%s,%s,%s,%s,%s,'message','none',false,
                %s::jsonb,decode(%s,'hex')) RETURNING id""",
            (
                when,
                freq,
                hashlib.sha256(f"event-{second}".encode()).hexdigest()[:32],
                recording,
                protocol,
                decoder,
                json.dumps(fields),
                key,
            ),
        ).fetchone()[0]
        return event_id, when, key

    def party(scheme: str, network: str, value: str, when: datetime) -> int:
        return pg.execute(
            """INSERT INTO radio.party(scheme,network,value,first_t,last_t)
            VALUES(%s,%s,%s,%s,%s) RETURNING id""",
            (scheme, network, value, when, when),
        ).fetchone()[0]

    first, first_t, _ = event(
        1,
        450_000_000,
        {
            "decoded": {"type": "control", "system": 72, "colour": 4},
            "parties": [
                {"scheme": "dmr-group", "value": "EX-TG1", "role": "group"},
                {"scheme": "dmr-radio", "value": "EX-1", "role": "sender"},
            ],
        },
    )
    second, second_t, _ = event(
        2,
        450_012_500,
        {
            "decoded": {"type": "control", "colour": 5},
            "parties": [
                {"scheme": "dmr-group", "value": "EX-TG2", "role": "group"},
                {"scheme": "dmr-radio", "value": "EX-1", "role": "sender"},
            ],
        },
    )
    third, third_t, _ = event(
        3,
        450_025_000,
        {
            "decoded": {"type": "control", "colour": 5},
            "parties": [{"scheme": "dmr-group", "value": "EX-TG2", "role": "group"}],
        },
    )
    group_one = party("dmr-group", "72", "EX-TG1", first_t)
    group_two = party("dmr-group", "", "EX-TG2", second_t)
    radio_one = party("dmr-radio", "72", "EX-1", first_t)
    radio_plain = party("dmr-radio", "", "EX-1", second_t)
    for event_id, when, role, who in (
        (first, first_t, "group", group_one),
        (first, first_t, "sender", radio_one),
        (second, second_t, "group", group_two),
        (second, second_t, "sender", radio_plain),
        (third, third_t, "group", group_two),
    ):
        pg.execute(
            "INSERT INTO radio.event_party(event_id,party_id,role,t) VALUES(%s,%s,%s,%s)",
            (event_id, who, role, when),
        )
    pg.execute(
        """INSERT INTO radio.measurement(event_id,party_id,t,name,value,unit)
        VALUES(%s,%s,%s,'level',1.0,'dB')""",
        (first, radio_one, first_t),
    )
    pg.execute(
        """INSERT INTO radio.position(event_id,party_id,t,geog,format)
        VALUES(%s,%s,%s,ST_SetSRID(ST_MakePoint(0,0),4326)::geography,'example')""",
        (first, radio_one, first_t),
    )


def test_upgrade_backfills_scoped_talkgroup_parties(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """An existing copy gets scoped party links before the viewer rebuilds identities."""
    prior = shutil.copytree(
        migrate._FOLDER,
        tmp_path / "prior",
        ignore=shutil.ignore_patterns(
            "0107_party-network-scopes.sql",
            "0111_identity-network.sql",
            "0112_scoped-party-names.sql",
        ),
    )
    start = datetime(2025, 1, 1, tzinfo=UTC)
    with monkeypatch.context() as old:
        old.setattr(migrate, "_FOLDER", prior)
        world: World = request.getfixturevalue("world")
        pg = world.pg
        _legacy_scoped_copy(pg, start)
        old_client = world.browser()
        change(old_client, "name", "Fallback name", subject="dmr-group::EX-TG1")
        assert (
            pg.execute(
                "SELECT 1 FROM viewer_derived.migration WHERE name='0111_identity-network'"
            ).fetchone()
            is None
        )
        assert (
            pg.execute(
                "SELECT 1 FROM radio.migration WHERE name='0107_party-network-scopes'"
            ).fetchone()
            is None
        )
        assert (
            pg.execute(
                "SELECT 1 FROM viewer.migration WHERE name='0112_scoped-party-names'"
            ).fetchone()
            is None
        )

    owner = world.folder / "upgrade.dsn"
    owner.write_text(servers.reader(pg, (world.folder / "local").read_text()))
    owner.chmod(0o600)
    pg.execute("GRANT CREATE ON SCHEMA radio TO viewer_read")
    pg.execute("GRANT ALL ON ALL TABLES IN SCHEMA radio TO viewer_read")
    pg.execute("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA radio TO viewer_read")
    world.config.write_text(
        world.config.read_text() + "upgrade_dsn_file='upgrade.dsn'\nupgrade_volume='.'\n"
    )
    world.settings = resolve(load(world.config).viewer, world.folder)
    client = world.browser()
    assert _settled(client) == "ready"

    assert pg.execute(
        "SELECT scheme,network,value FROM radio.party ORDER BY scheme,value,network"
    ).fetchall() == [
        ("dmr-group", "sys:72", "EX-TG1"),
        ("dmr-group", "cc:5@450012500", "EX-TG2"),
        ("dmr-group", "cc:5@450025000", "EX-TG2"),
        ("dmr-radio", "", "EX-1"),
    ]
    assert pg.execute(
        """SELECT p.scheme,p.value,p.network,ep.role FROM radio.event_party ep
        JOIN radio.party p ON p.id=ep.party_id JOIN radio.event e ON e.id=ep.event_id
        WHERE e.recording_id=(SELECT id FROM radio.recording WHERE path='/invented/upgrade-scoped.iq')
        ORDER BY e.t,p.scheme,p.value,ep.role"""
    ).fetchall() == [
        ("dmr-group", "EX-TG1", "sys:72", "group"),
        ("dmr-radio", "EX-1", "", "sender"),
        ("dmr-group", "EX-TG2", "cc:5@450012500", "group"),
        ("dmr-radio", "EX-1", "", "sender"),
        ("dmr-group", "EX-TG2", "cc:5@450025000", "group"),
    ]
    for table in ("measurement", "position"):
        assert pg.execute(
            f"""SELECT p.scheme,p.value,p.network FROM radio.{table} x
            JOIN radio.party p ON p.id=x.party_id
            JOIN radio.event e ON e.id=x.event_id
            WHERE e.recording_id=(SELECT id FROM radio.recording
                WHERE path='/invented/upgrade-scoped.iq')"""
        ).fetchall() == [("dmr-radio", "EX-1", "")]

    catch_up(world)
    scoped = "dmr-group:sys%3A72:EX-TG1"
    page = client.get("/api/v1/identities/one", params={"id": scoped})
    assert page.status_code == 200, page.text
    assert (page.json()["identity"]["name"], page.json()["identity"]["stored"]) == (
        "Fallback name",
        None,
    )
    change(client, "name", "Scoped name", subject=scoped, was=None)
    page = client.get("/api/v1/identities/one", params={"id": scoped}).json()
    assert (page["identity"]["name"], page["identity"]["stored"]) == ("Scoped name", "Scoped name")

    fresh = data.Recording(
        "upgrade-scoped-new", "EX-Receiver-1", datetime(2025, 1, 1, 1, tzinfo=UTC), data.TRUNKED
    )
    fresh.heard(
        "dmr",
        1,
        frequency_hz=data.TRUNKED,
        decoded={"type": "control", "talkgroup": "EX-TG1", "group": True, "system": 72, "colour": 4},
    )  # fmt: skip
    load_recording(world, fresh)
    catch_up(world)
    ids = pg.execute(
        """SELECT DISTINCT p.id FROM radio.event_party ep JOIN radio.party p ON p.id=ep.party_id
        JOIN radio.event e ON e.id=ep.event_id JOIN radio.recording r ON r.id=e.recording_id
        WHERE p.scheme='dmr-group' AND p.value='EX-TG1' AND p.network='sys:72'
        AND r.path LIKE '%upgrade-scoped%'"""
    ).fetchall()
    assert len(ids) == 1, "old and new observations share one scoped talkgroup party"
    page = client.get("/api/v1/identities/one", params={"id": scoped}).json()
    assert (page["identity"]["name"], page["identity"]["stored"]) == ("Scoped name", "Scoped name")
    assert page["events"] == 2


def test_upgrade_preserves_saved_scoped_party_names(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Remapping party networks preserves saved scoped names and entities safely."""
    prior = shutil.copytree(
        migrate._FOLDER,
        tmp_path / "prior",
        ignore=shutil.ignore_patterns(
            "0107_party-network-scopes.sql",
            "0111_identity-network.sql",
            "0112_scoped-party-names.sql",
        ),
    )
    start = datetime(2025, 1, 1, tzinfo=UTC)
    with monkeypatch.context() as old:
        old.setattr(migrate, "_FOLDER", prior)
        world: World = request.getfixturevalue("world")
        pg = world.pg
        _legacy_scoped_copy(pg, start)
        pg.execute(
            "INSERT INTO radio.protocol(name,family) VALUES('p25','p25') ON CONFLICT DO NOTHING"
        )
        dmr = pg.execute("SELECT id FROM radio.protocol WHERE name='dmr'").fetchone()[0]
        p25 = pg.execute("SELECT id FROM radio.protocol WHERE name='p25'").fetchone()[0]
        decoder = pg.execute("SELECT id FROM radio.decoder WHERE name='example-dmr'").fetchone()[0]
        recording = pg.execute(
            "SELECT id FROM radio.recording WHERE path='/invented/upgrade-scoped.iq'"
        ).fetchone()[0]

        def add_legacy(
            second: int,
            proto: int,
            freq: int,
            fields: dict,
            parties: list[tuple[str, str, str, str]],
        ) -> None:
            when = start + timedelta(seconds=second)
            key = hashlib.sha256(f"scoped-name-event-{second}".encode()).hexdigest()
            event_id = pg.execute(
                """INSERT INTO radio.hot_event(id,t,freq_hz,uid,recording_id,protocol_id,decoder_id,
                    kind,checked,encrypted,fields,event_key_bytes)
                VALUES(nextval('radio.event_id_seq'),%s,%s,%s,%s,%s,%s,'message','none',false,
                    %s::jsonb,decode(%s,'hex')) RETURNING id""",
                (
                    when,
                    freq,
                    hashlib.sha256(f"scoped-name-uid-{second}".encode()).hexdigest()[:32],
                    recording,
                    proto,
                    decoder,
                    json.dumps(fields),
                    key,
                ),
            ).fetchone()[0]
            for scheme, network, value, role in parties:
                party_id = pg.execute(
                    """INSERT INTO radio.party(scheme,network,value,first_t,last_t)
                    VALUES(%s,%s,%s,%s,%s)
                    ON CONFLICT (scheme,network,value) DO UPDATE SET last_t=GREATEST(radio.party.last_t,EXCLUDED.last_t)
                    RETURNING id""",
                    (scheme, network, value, when, when),
                ).fetchone()[0]
                pg.execute(
                    "INSERT INTO radio.event_party(event_id,party_id,role,t) VALUES(%s,%s,%s,%s)",
                    (event_id, party_id, role, when),
                )

        # Competing second system for EX-1 so EX-1 merges from 72 and 73 into ''.
        add_legacy(
            4,
            dmr,
            450_037_500,
            {
                "decoded": {"type": "control", "system": 73, "colour": 4},
                "parties": [{"scheme": "dmr-radio", "value": "EX-1", "role": "sender"}],
            },
            [("dmr-radio", "73", "EX-1", "sender")],
        )
        # System 74 talkgroup where the new scoped target already has a saved name.
        add_legacy(
            5,
            dmr,
            450_050_000,
            {
                "decoded": {"type": "control", "system": 74, "colour": 4},
                "parties": [{"scheme": "dmr-group", "value": "EX-TG4", "role": "group"}],
            },
            [("dmr-group", "74", "EX-TG4", "group")],
        )
        # P25 talkgroup splitting from legacy network '72' into two WACN scopes.
        add_legacy(
            6,
            p25,
            451_000_000,
            {
                "decoded": {"type": "control", "wacn": "1", "system": 72},
                "parties": [{"scheme": "p25-group", "value": "EX-TG9", "role": "group"}],
            },
            [("p25-group", "72", "EX-TG9", "group")],
        )
        add_legacy(
            7,
            p25,
            451_012_500,
            {
                "decoded": {"type": "control", "wacn": "2", "system": 72},
                "parties": [{"scheme": "p25-group", "value": "EX-TG9", "role": "group"}],
            },
            [("p25-group", "72", "EX-TG9", "group")],
        )

        old_client = world.browser()
        saved_tg1 = change(
            old_client, "name", "Legacy scoped dispatch", subject="dmr-group:72:EX-TG1"
        )
        change(old_client, "entity", "Site 72", subject="dmr-group:72:EX-TG1")
        change(old_client, "name", "Unscoped fallback", subject="dmr-group::EX-TG2")
        change(old_client, "name", "Already scoped", subject="dmr-group:sys%3A74:EX-TG4")
        change(old_client, "name", "Older name", subject="dmr-group:74:EX-TG4")
        change(old_client, "name", "North unit", subject="dmr-radio:72:EX-1")
        change(old_client, "name", "South unit", subject="dmr-radio:73:EX-1")
        change(old_client, "name", "County ops", subject="p25-group:72:EX-TG9")

    owner = world.folder / "upgrade.dsn"
    owner.write_text(servers.reader(pg, (world.folder / "local").read_text()))
    owner.chmod(0o600)
    pg.execute("GRANT CREATE ON SCHEMA radio TO viewer_read")
    pg.execute("GRANT ALL ON ALL TABLES IN SCHEMA radio TO viewer_read")
    pg.execute("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA radio TO viewer_read")
    world.config.write_text(
        world.config.read_text() + "upgrade_dsn_file='upgrade.dsn'\nupgrade_volume='.'\n"
    )
    world.settings = resolve(load(world.config).viewer, world.folder)
    client = world.browser()
    assert _settled(client) == "ready"
    catch_up(world)

    scoped = "dmr-group:sys%3A72:EX-TG1"
    page = client.get("/api/v1/identities/one", params={"id": scoped}).json()
    assert (
        page["identity"]["name"],
        page["identity"]["stored"],
        page["entity"],
        page["events"],
    ) == (
        "Legacy scoped dispatch",
        "Legacy scoped dispatch",
        "Site 72",
        1,
    )
    named_ids = {
        row["id"]: (row["name"], row["events"])
        for row in client.get("/api/v1/identities").json()["identities"]
    }
    assert scoped in named_ids and named_ids[scoped] == ("Legacy scoped dispatch", 1)
    assert "dmr-group:72:EX-TG1" not in named_ids

    # Search by migrated scoped name finds the remapped item.
    found = client.get(
        "/api/v1/search",
        params={"q": 'name:"Legacy scoped dispatch"', "filter": json.dumps({"routine": True})},
    )
    assert found.status_code == 200, found.text
    assert len(found.json()["items"]) == 1

    # Unscoped fallback stays unscoped.
    cc_page = client.get(
        "/api/v1/identities/one", params={"id": "dmr-group:cc%3A5%40450012500:EX-TG2"}
    ).json()
    assert (cc_page["identity"]["name"], cc_page["identity"]["stored"]) == (
        "Unscoped fallback",
        None,
    )

    # Existing target name was not overwritten and old conflicting edit was kept.
    tg4 = client.get("/api/v1/identities/one", params={"id": "dmr-group:sys%3A74:EX-TG4"}).json()
    assert (tg4["identity"]["name"], tg4["identity"]["stored"]) == (
        "Already scoped",
        "Already scoped",
    )
    assert "dmr-group:74:EX-TG4" in named_ids

    # Competing sources merging into dmr-radio::EX-1 did not overwrite or drop either edit.
    radio_page = client.get("/api/v1/identities/one", params={"id": "dmr-radio::EX-1"}).json()
    assert (radio_page["identity"]["name"], radio_page["identity"]["stored"]) == (None, None)
    assert named_ids["dmr-radio:72:EX-1"][0] == "North unit"
    assert named_ids["dmr-radio:73:EX-1"][0] == "South unit"

    # 1-to-many split preserved the name on both new scopes and removed the dead legacy subject.
    for wacn in ("1", "2"):
        split_id = f"p25-group:wacn%3A{wacn}-sys%3A72:EX-TG9"
        split = client.get("/api/v1/identities/one", params={"id": split_id}).json()
        assert (split["identity"]["name"], split["identity"]["stored"], split["events"]) == (
            "County ops",
            "County ops",
            1,
        )
    assert "p25-group:72:EX-TG9" not in named_ids

    # Clean 1-to-1 move keeps undo working on the original pre-upgrade change.
    undo = client.post(f"/api/v1/changes/{saved_tg1['id']}/undo")
    assert undo.status_code == 200, undo.text
    after_undo = client.get("/api/v1/identities/one", params={"id": scoped}).json()
    assert (after_undo["identity"]["name"], after_undo["identity"]["stored"]) == (None, None)


def _settled(client) -> str:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        reply = client.get("/readyz").json()
        if "status" in reply:
            return reply["status"]
        if reply["error"]["code"] != "upgrading":
            return reply["error"]["code"]
        time.sleep(0.02)
    pytest.fail("upgrade did not finish")


def test_startup_gate_requests(world: World) -> None:
    pg = world.pg
    saved = pg.execute(
        "SELECT checksum FROM viewer_derived.migration WHERE name='0006_summaries'"
    ).fetchone()
    pg.execute(
        "UPDATE viewer_derived.migration SET checksum=repeat('0',64) WHERE name='0006_summaries'"
    )
    client = world.browser()
    assert client.get("/healthz").status_code == 200
    body = {"kind": "name", "subject": "sensor::EX-101", "value": "Example"}
    write = client.post("/api/v1/changes", json=body, headers={"Idempotency-Key": "probe"})
    history = client.get("/api/v1/changes")
    assert (write.status_code, history.status_code) == (503, 503)
    assert write.json()["error"]["code"] == "wrong_schema"
    assert pg.execute("SELECT count(*) FROM viewer.change_set").fetchone() == (0,)
    assert pg.execute("SELECT count(*) FROM viewer.idempotency").fetchone() == (0,)
    assert client.get("/readyz").status_code == 503
    assert client.get("/api/v1/health").json()["database"]["state"] == "unavailable"
    pg.execute("UPDATE viewer_derived.migration SET checksum=%s WHERE name='0006_summaries'", saved)
    assert (
        client.post("/api/v1/changes", json=body, headers={"Idempotency-Key": "probe"}).status_code
        == 200
    )
    assert pg.execute("SELECT count(*) FROM viewer.change_set").fetchone() == (1,)


def test_startup_gate_worker(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    pg = world.pg
    pg.execute("INSERT INTO viewer.job(kind,spec) VALUES('probe','{}')")
    pg.execute("DELETE FROM viewer.migration WHERE name='0004_edits'")
    ticks = []

    async def exercise() -> None:
        lanes = worker._Lanes(world.settings)
        ran = asyncio.Event()

        async def tick(db: Database) -> None:
            ticks.append("started")
            await ran.wait()
            lanes.stop.set()

        async def step(conn, job: jobs.Job) -> bool:
            ran.set()
            return True

        monkeypatch.setattr(jobs, "TICKS", [(60, tick)])
        monkeypatch.setattr(jobs, "HANDLERS", {"probe": ("quick", step)})
        await asyncio.wait_for(lanes.all(), 8)

    asyncio.run(exercise())
    assert pg.execute("SELECT state,tries FROM viewer.job").fetchone() == ("waiting", 0)
    assert not ticks


def test_detached_start_rechecks_the_replacement(world: World) -> None:
    world.pg.execute("DROP SCHEMA radio CASCADE")
    client = world.browser()
    assert client.get("/readyz").status_code == 503
    reply = client.get("/api/v1/summary/channels")
    assert reply.status_code == 503
    assert reply.json()["error"]["code"] == "no_copy"
    assert reply.json()["error"]["retry"] is True

    world.pg.execute("CREATE SCHEMA radio")
    world.build()
    world.pg.execute("UPDATE radio.migration SET checksum=repeat('0',64)")
    # No readiness probe between requests: the detached read must not have opened the gate.
    assert client.get("/api/v1/changes").json()["error"]["code"] == "wrong_schema"
    body = {"kind": "name", "subject": "sensor::EX-101", "value": "Example"}
    assert client.post("/api/v1/changes", json=body).status_code == 503
    assert world.pg.execute("SELECT count(*) FROM viewer.change_set").fetchone() == (0,)


def test_missing_migration_blocks_readiness(world: World) -> None:
    client = world.browser()
    assert client.get("/readyz").status_code == 200
    world.pg.execute("DELETE FROM viewer_derived.migration WHERE name='0006_summaries'")
    reply = client.get("/readyz")
    assert reply.status_code == 503
    assert reply.json()["error"]["code"] == "wrong_schema"


def test_later_release(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = shutil.copytree(migrate._FOLDER, world.folder / "sql")
    monkeypatch.setattr(migrate, "_FOLDER", folder)
    client = world.browser()
    upgrade = folder / "edit" / "9999_example.sql"
    statement = b"CREATE TABLE example(word text); INSERT INTO example(word) VALUES ('kept');"
    upgrade.write_bytes(statement)
    assert client.get("/readyz").status_code == 503
    args = ["viewer", "migrate", "--config", str(world.config)]
    assert cli.main(args) == cli.OK
    assert cli.main(args) == cli.OK
    assert world.pg.execute("SELECT word FROM viewer.example").fetchall() == [("kept",)]
    assert world.pg.execute(
        "SELECT checksum FROM viewer.migration WHERE name='9999_example'"
    ).fetchone() == (hashlib.sha256(statement).hexdigest(),)
    assert client.get("/readyz").status_code == 200

    upgrade.write_bytes(statement + b"\n")
    assert client.get("/readyz").status_code == 503
    assert cli.main(args) == cli.FAILED
    upgrade.unlink()
    assert cli.main(args) == cli.FAILED
    assert client.get("/readyz").status_code == 503
    assert world.pg.execute("SELECT word FROM viewer.example").fetchall() == [("kept",)]


def test_refuse_untracked_radio(postgres) -> None:
    pg, _ = postgres
    pg.execute(
        "CREATE TABLE radio.search_version(version int); INSERT INTO radio.search_version(version) VALUES (1)"
    )
    with pytest.raises(ValueError, match="radio"):
        listen_search.initialise(pg)
    assert pg.execute(
        "SELECT to_regclass('radio.event'),to_regclass('radio.migration')"
    ).fetchone() == (None, None)


@pytest.mark.parametrize(
    "damage",
    [
        "DROP TABLE IF EXISTS radio.encrypted_copy",
        "DROP TRIGGER IF EXISTS encrypted_copy ON radio.call",
        "ALTER TABLE radio.call DISABLE TRIGGER USER",
    ],
)
def test_missing_copy_marks(world: World, damage: str) -> None:
    world.pg.execute(damage)
    assert world.browser().get("/readyz").status_code == 503
    with pytest.raises(ValueError, match="copy marks"):
        listen_search.initialise(world.pg)
    with pytest.raises(ValueError, match="copy marks"):
        migrate.migrate(world.settings)


def test_upgrade_keeps_shipped_copy_marks_baseline(postgres) -> None:
    pg, _ = postgres
    scripts = migrate._scripts("radio")
    with pg.transaction():
        migrate.apply(pg, "radio", only=[name for name in scripts if name < "0106"])
    pg.execute(
        "UPDATE radio.migration SET checksum=%s WHERE name='0081_copy_marks'",
        (_SHIPPED_COPY_MARKS,),
    )
    listen_search.initialise(pg)
    baseline = hashlib.sha256((migrate._BASE / "listen_copy_marks.sql").read_bytes()).hexdigest()
    assert baseline == _SHIPPED_COPY_MARKS
    assert pg.execute(
        "SELECT checksum FROM radio.migration WHERE name='0081_copy_marks'"
    ).fetchone() == (_SHIPPED_COPY_MARKS,)
    assert pg.execute(
        "SELECT 1 FROM radio.migration WHERE name='0106_copy-mark-audio'"
    ).fetchone() == (1,)
    pg.execute("INSERT INTO recording(uid,path,start) VALUES(gen_random_uuid(),'example',now())")
    pg.execute("INSERT INTO decoder(name,version) VALUES('example','1')")
    event = pg.execute(
        """INSERT INTO event(t,freq_hz,uid,event_key_bytes,recording_id,decoder_id,kind,checked)
        SELECT now(),100000,gen_random_uuid(),decode(repeat('ab',32),'hex'),r.id,d.id,'call','passed'
        FROM recording r CROSS JOIN decoder d RETURNING id"""
    ).fetchone()[0]
    pg.execute(
        """INSERT INTO call(event_id,status,mp3,observed_encrypted,observed_available,restricted)
        VALUES(%s,'audio','invented.mp3',false,true,false)""",
        (event,),
    )
    pg.execute(
        """INSERT INTO encrypted_copy(recording,event_key,status,encrypted)
        SELECT r.uid,e.event_key,'unknown',false FROM recording r JOIN event e ON e.recording_id=r.id"""
    )
    pg.execute("SELECT encrypted_copy_mark(%s::bigint[])", ([event],))
    check = """SELECT e.encrypted,c.status,c.mp3 FROM event e JOIN call c ON c.event_id=e.id
        WHERE e.id=%s"""
    assert pg.execute(check, (event,)).fetchone() == (
        True,
        "encrypted-skip",
        "invented.mp3",
    )
    pg.execute("UPDATE call SET mp3=NULL WHERE event_id=%s", (event,))
    assert pg.execute(check, (event,)).fetchone() == (
        True,
        "encrypted-skip",
        "invented.mp3",
    )


def test_radio_drift(world: World) -> None:
    world.pg.execute("UPDATE radio.migration SET checksum=repeat('0',64)")
    with pytest.raises(ValueError, match="checksum"):
        listen_search.initialise(world.pg)
    with pytest.raises(ValueError, match="checksum"):
        migrate.migrate(world.settings)
    assert world.browser().get("/readyz").status_code == 503


def test_loader_upgrade_and_control(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    pg = world.pg
    pg.execute("CREATE SCHEMA control; GRANT USAGE ON SCHEMA control TO example_read")
    listen_search.initialise(pg)
    pg.execute("GRANT SELECT ON control.migration TO example_read")
    client = world.browser()
    assert client.get("/readyz").status_code == 200
    folder = shutil.copytree(migrate._FOLDER, world.folder / "sql")
    monkeypatch.setattr(migrate, "_FOLDER", folder)
    (folder / "control").mkdir(exist_ok=True)
    (folder / "control" / "9999_example.sql").write_text("CREATE TABLE example(id int)")
    script = folder / "radio" / "9999_example.sql"
    script.write_text("CREATE TABLE example(id int)")
    assert client.get("/readyz").status_code == 503
    listen_search.initialise(pg)
    assert pg.execute("SELECT count(*) FROM radio.example,control.example").fetchone() == (0,)
    assert client.get("/readyz").status_code == 200
    script.unlink()
    (folder / "control" / "9999_extra.sql").write_text("CREATE TABLE extra(id int)")
    with pytest.raises(ValueError, match="missing migration"):
        listen_search.initialise(pg)
    assert pg.execute("SELECT to_regclass('control.extra')").fetchone() == (None,)


def test_refuse_old_viewer_without_partial_upgrade(world: World) -> None:
    pg = world.pg
    pg.execute(
        "DROP SCHEMA viewer CASCADE; ALTER TABLE viewer_derived.migration DROP COLUMN checksum"
    )
    with pytest.raises(ValueError, match="unsupported viewer_derived"):
        migrate.migrate(world.settings)
    assert pg.execute("SELECT to_regnamespace('viewer')").fetchone() == (None,)
    assert world.browser().get("/readyz").status_code == 503


def test_schema_owner_without_database_create(postgres) -> None:
    pg, _ = postgres
    pg.execute("CREATE ROLE example_edit; ALTER SCHEMA radio OWNER TO example_edit")
    with pg.transaction():
        pg.execute("SET LOCAL ROLE example_edit")
        listen_search.initialise(pg)
        assert pg.execute("SHOW lock_timeout").fetchone() == ("10s",)
        assert pg.execute("SELECT count(*) FROM radio.event").fetchone() == (0,)
        assert pg.execute("SELECT to_regnamespace('control')").fetchone() == (None,)


def test_refuse_partial_signal_layout(world: World) -> None:
    world.pg.execute("ALTER TABLE radio.signal_shape DROP COLUMN evidence")
    with pytest.raises(ValueError, match="unsupported radio signal layout"):
        listen_search.initialise(world.pg)
    assert world.browser().get("/readyz").status_code == 503


def test_incomplete_restore(world: World) -> None:
    world.pg.execute("ALTER TABLE viewer_derived.loaded DROP COLUMN recording CASCADE")
    assert world.browser().get("/readyz").status_code == 503
