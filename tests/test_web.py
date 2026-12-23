"""Every path of the page's interface, and who is refused."""

from __future__ import annotations

import io
import json
import tarfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from airsweeper.analyse import Analyser
from airsweeper.catalogue import Catalogue
from airsweeper.config import Config, Storage, Web
from airsweeper.sigmf import meta_path, read_meta, write_meta
from airsweeper.storage import Folder
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement
from airsweeper.web import create_app
from tests.helpers import record

CONFIG = Config(storage=Storage(reserve_gb=0.001), web=Web(hosts=("radio.example",)))
HERE = ("127.0.0.1", 50_000)


@pytest.fixture(scope="module")
def folder(tmp_path_factory: pytest.TempPathFactory) -> Folder:
    made = Folder(tmp_path_factory.mktemp("data"))
    made.make()
    placed = [
        Placement(generators()[t], hz, 25.0)
        for t, hz in (("carrier", 433_200_000), ("nfm-voice", 432_700_000))
    ]
    record(made.recordings, placed, 3.0)[1].close()
    analyser = Analyser(made, CONFIG)
    analyser.run(once=True)
    analyser.close()
    return made


@pytest.fixture
def client(folder: Folder) -> Iterator[TestClient]:
    with TestClient(create_app(folder, CONFIG), base_url="http://localhost", client=HERE) as made:
        yield made


def test_signals(client: TestClient) -> None:
    everything = client.get("/api/signals").json()
    assert everything["total"] == 2
    assert [s["type"]["id"] for s in everything["signals"]] == ["nfm-voice", "carrier"]
    get = lambda **q: client.get("/api/signals", params=q).json()["total"]
    assert get(low=433_000_000) == 1
    assert get(high=433_000_000) == 1
    assert get(type="analogue-voice") == 1  # a parent finds its children
    assert get(kind="interference") == 1
    assert get(limit=1) == 2


def test_how_a_signal_was_found_and_named(client: TestClient) -> None:
    heard = {s["type"]["id"]: s for s in client.get("/api/signals").json()["signals"]}
    assert [m["id"] for m in heard["carrier"]["found_by"]] == ["steady"]
    assert [m["id"] for m in heard["carrier"]["named_by"]] == ["shape"]
    one = client.get(f"/api/signals/{heard['carrier']['id']}").json()
    assert one["named_by"][0]["label"] == one["observations"][0]["named_by"]
    assert one["found_by"][0]["label"] == one["observations"][0]["found_by"]
    get = lambda **q: client.get("/api/signals", params=q).json()["total"]
    assert get(found="steady", basis="shape") == 2
    assert get(found="scan") == get(basis="checksum") == 0


def test_one_signal_with_its_evidence(client: TestClient) -> None:
    one = client.get("/api/signals/1").json()
    observation = one["observations"][0]
    assert observation["evidence"]
    assert observation["measurements"]["occupied_hz"] > 0
    assert one["recordings"][0]["name"] == "scene"
    assert client.get("/api/signals/999").status_code == 404


@pytest.mark.parametrize(
    "path",
    ["status", "groups", "recordings", "bands", "slices", "detectors", "spectrum?points=200"],
)
def test_other_paths(client: TestClient, path: str) -> None:
    answer = client.get(f"/api/{path}")
    assert answer.status_code == 200
    assert answer.json()


def test_a_recording_says_what_could_be_missed(client: TestClient) -> None:
    made = client.get("/api/quiet/1").json()
    assert made["recordings"] == 1
    assert "2 found; nothing else above these levels" in made["verdict"]
    assert client.get("/api/quiet/999").status_code == 404


def test_a_doubt_about_a_signal_is_shown(client: TestClient, folder: Folder) -> None:
    doubt = json.dumps({"kind": "offset", "hz": -12_300, "slices": 5, "of": 9, "number": 0})
    change = "UPDATE signal SET suspect = ? WHERE type = 'carrier'"
    catalogue = Catalogue(folder.catalogue)
    catalogue.db.execute(change, (doubt,))
    (one,) = client.get("/api/signals", params={"kind": "suspect"}).json()["signals"]
    catalogue.db.execute(change, (None,))
    catalogue.close()
    assert "12.3 kHz below the tuned centre in 5 of 9 slices" in one["suspect"]
    assert client.get("/api/signals", params={"kind": "suspect"}).json()["total"] == 0


def test_spectrum_shows_the_signal(client: TestClient) -> None:
    query = {"low": 433_190_000, "high": 433_210_000, "points": 40}
    levels = client.get("/api/spectrum", params=query).json()["radios"][0]["max_db"]
    assert max(range(40), key=levels.__getitem__) in range(17, 23)


def test_waterfall(client: TestClient) -> None:
    made = client.get("/api/waterfall/1", params={"columns": 100}).json()
    assert made["columns"] == 100
    assert made["rows"] > 10
    assert made["gaps"] == []


def test_waterfall_says_where_samples_are_missing(client: TestClient, folder: Folder) -> None:
    whole = read_meta(meta_path(folder.recordings, "scene"))
    write_meta(folder.recordings, replace(whole, gaps=((whole.rate_hz, whole.rate_hz // 4),)))
    made = client.get("/api/waterfall/1").json()
    write_meta(folder.recordings, whole)
    assert made["gaps"] == [[1.0, 0.25]]


@pytest.mark.parametrize(
    "query",
    [
        *("low=x", "limit=99999", "sort=name;drop", "certainty=sure", "low=-1", "low=nan"),
        *("found=luck", "basis=hope"),
    ],
)
def test_bad_values_are_refused(client: TestClient, query: str) -> None:
    answer = client.get(f"/api/signals?{query}")
    assert answer.status_code == 400
    assert "error" in answer.json()


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("localhost:8080", 200),
        ("203.0.113.5:8080", 200),
        ("[::1]:8080", 200),
        ("radio.example", 200),
        ("evil.example", 403),
        ("localhost.evil.example", 403),
    ],
)
def test_host_names(client: TestClient, host: str, status: int) -> None:
    for path in ("/api/status", "/"):
        assert client.get(path, headers={"host": host}).status_code == status


CUT = {"recording": 1, "low": 433_190_000, "high": 433_210_000}


def test_a_cut_is_a_sigmf_pair(client: TestClient) -> None:
    answer = client.get("/api/cut", params=CUT)
    assert answer.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(answer.content)) as tar:
        assert sorted(Path(n).suffix for n in tar.getnames()) == [".sigmf-data", ".sigmf-meta"]
        handle = tar.extractfile(next(n for n in tar.getnames() if n.endswith("-meta")))
        assert handle is not None
        notes = json.load(handle)["annotations"]
    # the signal in the cut and not the other one, with how it was found and named
    assert [n["core:label"] for n in notes] == ["Bare carrier"]
    assert "found by the average" in notes[0]["core:comment"]
    assert "named by the shape" in notes[0]["core:comment"]
    assert 433_190_000 < notes[0]["core:freq_lower_edge"] < notes[0]["core:freq_upper_edge"]


def test_a_cut_needs_the_same_machine_or_a_setting(folder: Folder, client: TestClient) -> None:
    assert client.get("/api/cut", params=CUT, headers={"host": "203.0.113.5"}).status_code == 403
    # another computer that says it is this one
    app, away = create_app(folder, CONFIG), ("203.0.113.9", 50_000)
    with TestClient(app, base_url="http://localhost", client=away) as other:
        assert other.get("/api/cut", params=CUT).status_code == 403
        assert other.get("/api/status").status_code == 200
    shared = replace(CONFIG, web=Web(share_samples=True))
    with TestClient(create_app(folder, shared), base_url="http://203.0.113.5") as other:
        assert other.get("/api/cut", params=CUT).status_code == 200


def test_a_cut_of_nothing_is_refused(client: TestClient) -> None:
    assert client.get("/api/cut", params=CUT | {"high": 0}).status_code == 400
    assert client.get("/api/cut", params=CUT | {"recording": 9}).status_code == 404
    assert client.get("/api/cut", params=CUT | {"low": 1, "high": 9000}).status_code == 400


def test_the_page_loads_nothing_from_elsewhere(client: TestClient) -> None:
    answer = client.get("/")
    assert "default-src 'self'" in answer.headers["content-security-policy"]
    static = Path(__file__).parents[1] / "src/airsweeper/web/static"
    for path in static.iterdir():
        text = path.read_text("utf-8").replace("http://www.w3.org/2000/svg", "")
        assert "http://" not in text
        assert "https://" not in text
        assert "innerHTML" not in text
