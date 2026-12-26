"""Look up a generated recording that is outside the first page."""

from pathlib import Path

from starlette.testclient import TestClient

from airsweeper.analyse import Analyser
from airsweeper.config import Config, Storage
from airsweeper.storage import Folder
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement
from airsweeper.web import create_app
from tests.helpers import record

CONFIG = Config(storage=Storage(reserve_gb=0.001))


def make_recordings(root: Path) -> Folder:
    folder = Folder(root)
    folder.make()
    placed = [Placement(generators()["carrier"], 433_000_000, 25.0)]
    for name, centre in (("upper", 433_050_000), ("lower", 432_950_000)):
        _, reader = record(
            folder.recordings, placed, 1.0, centre_hz=centre, rate_hz=240_000, name=name
        )
        reader.close()
    analyser = Analyser(folder, CONFIG)
    try:
        analyser.run(once=True)
    finally:
        analyser.close()
    return folder


def test_recording_lookup_outside_first_page(tmp_path: Path) -> None:
    folder = make_recordings(tmp_path)
    with TestClient(create_app(folder, CONFIG), base_url="http://localhost") as client:
        page = client.get("/api/recordings", params={"limit": 1}).json()
        assert page["total"] == 2
        assert [row["name"] for row in page["recordings"]] == ["lower"]
        rest = client.get("/api/recordings", params={"limit": 1, "offset": 1}).json()
        (recording,) = rest["recordings"]
        assert recording["name"] == "upper"
        assert recording["observations"] == 1

        answer = client.get(f"/api/recordings/{recording['id']}")
        assert answer.status_code == 200, "A recording outside the first page must open by id"
        assert answer.json() == recording

        for missing in (999, 2**63):
            absent = client.get(f"/api/recordings/{missing}")
            assert absent.status_code == 404
            assert absent.json() == {"error": "no such recording"}
