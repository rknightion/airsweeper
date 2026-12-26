"""Generated harvest to private browser snapshots. Run this file to serve a disposable example."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pytest
import uvicorn
from PIL import Image
from starlette.testclient import TestClient

from airsweeper import listen_feed, listen_sondes, listen_space, listen_store
from airsweeper.catalogue import Catalogue
from airsweeper.config import Config, Web
from airsweeper.harvest import bundles, decode, store
from airsweeper.harvest.leases import PlanError
from airsweeper.storage import Folder
from airsweeper.synth import satellite, sondes
from airsweeper.web import create_app

API = "/api/messages"


def _generate(root, source):
    rng = np.random.default_rng(47)
    pictures = root / "pictures"
    pictures.mkdir(mode=0o700)
    wave = satellite.weather(rng, 0.1, 72000)
    pixels = np.clip(127 + 90 * wave.real[:8192], 0, 255).astype("uint8").reshape(64, 128)
    temp = pictures / "example.png"
    Image.fromarray(pixels).save(temp)
    image = pictures / (bundles.sha(temp) + ".png")
    temp.chmod(0o600)
    temp.rename(image)
    common = {"recording": "generated", "frequency_hz": 400000000, "utc": "2025-01-01T00:00:00Z"}

    def packet(mode, check, decoded, second, **extra):
        decoder = "packet-" + mode
        return dict(
            {**common, "utc": f"2025-01-01T00:00:0{second}Z"},
            mode=mode,
            check=check,
            passed=True,
            decoded=decoded,
            decoder=decoder,
            decoder_version=decode.build(decoder),
            **extra,
        )

    check, data = listen_space.telemetry(sondes.noise(rng, 32), [("GEOSCAN", 1200)])
    report = packet("sat-telemetry", check, data, 1)
    raw = {"type": "RS41", "frame": 4, "id": "generated", "temp": -12, "lat": 1, "lon": 0}
    fix = next(listen_sondes.records(json.dumps(raw).encode(), "rs41"))
    position = packet("rs41", "block CRC", fix, 2, format="rs41", latitude=1, longitude=0)
    picture = packet(
        "lrpt",
        "CCSDS Reed-Solomon (255,223)",
        {
            "type": "lrpt",
            "variant": "meteor_m2-x_lrpt",
            "image": image.name,
            "frames_in_run": 5,
            "width": 128,
            "height": 64,
        },
        3,
    )
    note = dict(
        common, mode="data", check="synthetic", passed=True, decoded={"text": "generated note"}
    )
    with store.connect(source, {}) as (db, run):
        listen_store.write(
            db,
            run,
            source,
            [
                ("calls", dict(common, mode="dmr", slot=1, seconds=2, status="audio")),
                ("messages", note),
                ("messages", report),
                ("positions", position),
                ("messages", picture),
            ],
        )
    return image


def _app(root, case):
    source = root / "source"
    image = _generate(root, source)
    calls = root / "calls.db"
    listen_feed.publish(source / "harvest.db", calls, source)
    feed = root / "messages.db"
    os.environ.pop("AIRSWEEPER_MESSAGES", None)
    os.environ.pop("AIRSWEEPER_PICTURES", None)
    if case != "off":
        from airsweeper.web import message_feed

        message_feed.local(source / "harvest.db", feed)
        os.environ["AIRSWEEPER_MESSAGES"] = str(calls if case == "old" else feed)
        os.environ["AIRSWEEPER_PICTURES"] = str(image.parent)
        if case in ("unsafe", "missing"):
            outside = root / image.name
            image.rename(outside)
            if case == "unsafe":
                image.symlink_to(outside)
    folder = Folder(root)
    folder.make()
    Catalogue(folder.catalogue).close()
    return create_app(folder, Config(web=Web(conversation_database=str(calls)))), image


def _client(root):
    return TestClient(create_app(Folder(root), Config()), base_url="http://localhost")


def test_private_messages_off(tmp_path, monkeypatch):
    monkeypatch.delenv("AIRSWEEPER_MESSAGES", raising=False)
    with _client(tmp_path) as client:
        for path in (API, API + "/pictures/" + "a" * 64 + ".png"):
            answer = client.get(path)
            assert answer.status_code == 404
            assert answer.headers["content-type"] == "application/json"
            assert "AIRSWEEPER_MESSAGES" in answer.json()["error"]


def test_publish_and_filter(tmp_path, monkeypatch):
    from airsweeper.web import message_feed

    root = tmp_path / "source"
    image = _generate(tmp_path, root)
    source = root / "harvest.db"
    feed = tmp_path / "messages.db"
    monkeypatch.setenv("AIRSWEEPER_MESSAGES", str(feed))
    monkeypatch.setenv("AIRSWEEPER_PICTURES", str(image.parent))
    message_feed.local(source, feed)
    with _client(tmp_path) as client:
        page = client.get(API).json()
        assert [row["mode"] for row in page["items"]] == ["lrpt", "rs41", "sat-telemetry"]
        assert page["items"][1]["fields"] == {
            "latitude": 1,
            "longitude": 0,
            "temp C": -12,
            "frame": 4,
        }
        assert page["items"][2]["fields"] == {"octets": 32}
        assert page["items"][2]["check"] == "GEOSCAN CRC16"
        assert page["pictures"][0]["picture"] == image.name
        assert (
            client.get(
                API,
                params={
                    "type": "RS41",
                    "from": "2025-01-01T00:00:02",
                    "to": "2025-01-01T00:00:03",
                    "low": 400000000,
                    "high": 400000000,
                },
            ).json()["items"]
            == page["items"][1:2]
        )
        for query in ("high=399999999", "low=400000001", "to=2025-01-01", "type=other"):
            assert client.get(API + "?" + query).json() == {"items": [], "pictures": []}
        assert client.get(API + "?from=bad").status_code == 400
        picture = API + "/pictures/" + image.name
        assert client.get(picture).headers["content-type"] == "image/png"
        outside = tmp_path / image.name
        image.rename(outside)
        assert client.get(picture).status_code == 404
        image.symlink_to(outside)
        assert client.get(picture).status_code == 404
        image.unlink()
        image.write_bytes(b"not an image")
        assert client.get(picture).status_code == 404
        assert client.get(API).json()["items"] == page["items"]
        listen_feed.publish(source, tmp_path / "old.db", root)
        monkeypatch.setenv("AIRSWEEPER_MESSAGES", str(tmp_path / "old.db"))
        with _client(tmp_path) as old:
            assert old.get(API).json() == {"items": [], "pictures": []}
    assert b"frame_hex" not in feed.read_bytes()
    assert b"generated note" not in feed.read_bytes()


@pytest.mark.parametrize(
    "change",
    (
        "protocol='VDL-2'",
        "decoder='packet-adsb'",
        "frame_type='Mode S'",
        "variant='AIS'",
        "check_kind=''",
        "version='unknown'",
        "fields=json_set(fields,'$.decoded.type','ACARS')",
        "fields=json_set(fields,'$.decoded.protected',1)",
        "fields=json_set(fields,'$.decoded.system','AIS')",
        "fields=json_set(fields,'$.passed',0)",
        # SQLite's generated sample_offset accepts JSON5. It is not a writer JSON record.
        "fields='{unquoted:1}'",
        "fields=replace(fields,'{','{\"encrypted\":true,\"encrypted\":false,')",
    ),
)
def test_untrusted_rows(tmp_path, monkeypatch, change):
    from airsweeper.web import message_feed

    source = tmp_path / "source"
    _generate(tmp_path, source)
    dbfile = source / "harvest.db"
    feed = tmp_path / "messages.db"
    monkeypatch.setenv("AIRSWEEPER_MESSAGES", str(feed))
    with closing(sqlite3.connect(dbfile)) as db:
        db.execute("UPDATE messages SET encrypted=1 WHERE protocol='lrpt'")
        db.execute("UPDATE messages SET passed=0 WHERE protocol='rs41'")
        db.execute(f"UPDATE messages SET {change} WHERE protocol='sat-telemetry'")
        db.commit()
    message_feed.local(dbfile, feed)
    with _client(tmp_path) as client:
        assert client.get(API).json() == {"items": [], "pictures": []}, change


def test_position_only_and_publication_guards(tmp_path, monkeypatch):
    from airsweeper.web import message_feed

    root = tmp_path / "source"
    image = _generate(tmp_path, root)
    source = root / "harvest.db"
    feed = tmp_path / "messages.db"
    monkeypatch.setenv("AIRSWEEPER_MESSAGES", str(feed))
    monkeypatch.delenv("AIRSWEEPER_PICTURES", raising=False)
    with closing(sqlite3.connect(source)) as db:
        db.execute("""UPDATE messages SET fields=json_remove(fields,'$.decoded.telemetry')
            WHERE protocol='rs41'""")
        db.commit()
    message_feed.local(source, feed)
    with _client(tmp_path) as client:
        page = client.get(API).json()
        assert page["items"][1]["fields"] == {"latitude": 1, "longitude": 0}
        assert not page["pictures"]
        assert client.get(API + "/pictures/" + image.name).status_code == 404
        feed.chmod(0o644)
        assert client.get(API).status_code == 503
        feed.chmod(0o600)
    monkeypatch.setenv("AIRSWEEPER_MESSAGES", str(source))
    with _client(tmp_path) as client:
        assert client.get(API).status_code == 503
    with pytest.raises(ValueError, match="separate"):
        message_feed.local(source, source)


def test_bounded_gallery_and_list(tmp_path, monkeypatch):
    from airsweeper.web import message_feed

    source = tmp_path / "source"
    image = _generate(tmp_path, source)
    with closing(sqlite3.connect(source / "harvest.db")) as db:
        row = db.execute("SELECT fields FROM messages WHERE protocol='lrpt'").fetchone()
        db.execute("DELETE FROM messages WHERE protocol='lrpt'")
        db.commit()
        reports = []
        for n in range(55):
            report = json.loads(row[0])
            report["utc"] = f"2025-01-01T00:01:{n:02d}Z"
            reports.append(("messages", report))
        listen_store.write(db, 1, source, reports)
    feed = tmp_path / "messages.db"
    message_feed.local(source / "harvest.db", feed)
    monkeypatch.setenv("AIRSWEEPER_MESSAGES", str(feed))
    monkeypatch.setenv("AIRSWEEPER_PICTURES", str(image.parent))
    with _client(tmp_path) as client:
        page = client.get(API).json()
        assert [row["utc"] for row in page["items"]] == [
            f"2025-01-01T00:01:{n:02d}.000000Z" for n in range(54, 4, -1)
        ]
        assert page["pictures"] == [dict(row, picture=image.name) for row in page["items"][:8]]


def test_shared(tmp_path, monkeypatch):
    from airsweeper.web import message_feed

    root = tmp_path / "results"
    plan = "b" * 64
    folder = root / plan / "1" / "2"
    _generate(tmp_path, folder)
    bundles.seal(folder)
    digest = bundles.sha(folder / "manifest.json")
    index = tmp_path / "index.csv"
    index.write_text(f"{plan},1,2,,{digest}\n")
    feed = tmp_path / "messages.db"
    monkeypatch.setenv("AIRSWEEPER_MESSAGES", str(feed))
    message_feed.shared(index, feed, root, root)
    with _client(tmp_path) as client:
        assert [row["mode"] for row in client.get(API).json()["items"]] == [
            "lrpt",
            "rs41",
            "sat-telemetry",
        ]
        release = tmp_path / "index.json"
        layer = {
            "plan": plan,
            "artifact": 2,
            "legacy": None,
            "digest": digest,
            "readers": ["packet-rs41"],
        }
        release.write_text(json.dumps({"recordings": [{"ordinal": 1, "layers": [layer]}]}))
        message_feed.shared(release, feed, root, root)
        assert [row["mode"] for row in client.get(API).json()["items"]] == ["rs41"]
        assert not client.get(API).json()["pictures"]
        bundles.verify(folder, digest)
        # A stale index must not replace the last authenticated snapshot.
        index.write_text(f"{plan},1,2,,{'0' * 64}\n")
        with pytest.raises(PlanError, match="digest mismatch"):
            message_feed.shared(index, feed, root, root)
        assert [row["mode"] for row in client.get(API).json()["items"]] == ["rs41"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("off", "old", "missing", "unsafe", "ready"))
    parser.add_argument("port", type=int)
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        app, _ = _app(Path(folder).resolve(), args.case)
        uvicorn.run(app, port=args.port, access_log=False)
