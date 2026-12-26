"""Exercise the signal page's time controls against generated SigMF archives."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
from contextlib import closing
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from airsweeper.catalogue import Analysis, Catalogue, Observed
from airsweeper.config import Config
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.naming import Named
from airsweeper.sigmf import Reader, meta_path, read_meta
from airsweeper.storage import Folder
from airsweeper.web import create_app
from tests.helpers import record


def make_cut_recordings(root: Path) -> Folder:
    """Generate samples and seed observations without involving the detectors."""
    folder = Folder(root)
    folder.make()
    with closing(Catalogue(folder.catalogue)) as db:
        for name, hz, rate, half, seconds in (
            ("wide", 200_000_000, 250_000, 100_000, 60.0),
            ("narrow", 201_000_000, 48_000, 500, 0.900125),
        ):
            meta, reader = record(
                folder.recordings, [], seconds, centre_hz=hz, rate_hz=rate, name=name
            )
            reader.close()
            candidate = Candidate(0, hz - half, hz + half, hz, 20, 22, 1, (Span(0, seconds),))
            heard = Observed(candidate, Named(None, Certainty.UNKNOWN), None, (), True)
            db.store(db.add_recording(meta, 0), Analysis("fixture", 1, 1, -90, 0, 0, (), (heard,)))
    return folder


def read_cut(
    data: bytes, rate: int, samples: int, width: int, *, iq: bytes | None = None
) -> dict[str, Any]:
    """Read the pair without unpacking it on disk; check the IQ payload size and format."""
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = tar.getmembers()
        assert sorted(Path(member.name).suffix for member in members) == [
            ".sigmf-data",
            ".sigmf-meta",
        ]
        samples_file = next(member for member in members if member.name.endswith(".sigmf-data"))
        assert samples_file.size == samples * 8
        if iq is not None:
            payload = tar.extractfile(samples_file)
            assert payload is not None
            assert payload.read() == iq
        handle = tar.extractfile(
            next(member for member in members if member.name.endswith("-meta"))
        )
        assert handle is not None
        meta = json.load(handle)
    info = meta["global"]
    assert info["core:datatype"] == "cf32_le"
    assert info["core:sample_rate"] == rate
    assert info["airsweeper:samples"] == samples
    assert info["airsweeper:usable_hz"] == width
    return meta["captures"][0]


def test_web_app_cut(tmp_path: Path) -> None:
    folder = make_cut_recordings(tmp_path)
    with TestClient(
        create_app(folder, Config()), base_url="http://localhost", client=("127.0.0.1", 50_000)
    ) as client:
        signals = {}
        for signal in client.get("/api/signals").json()["signals"]:
            detail = client.get(f"/api/signals/{signal['id']}").json()
            (observation,) = detail["observations"]
            signals[observation["recording_name"]] = detail
        result = subprocess.run(
            ["node", Path(__file__).with_name("web_app_cut.mjs")],
            capture_output=True,
            text=True,
            input=json.dumps(signals),
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        wide, selected, narrow = json.loads(result.stdout)

        archive = client.get(wide)
        assert archive.status_code == 200
        assert archive.headers["content-type"] == "application/x-tar"
        whole_start = read_cut(archive.content, 250_000, 8_138_021, 240_000)["core:datetime"]
        del archive
        original = read_meta(meta_path(folder.recordings, "wide"))
        assert whole_start == original.start.replace("Z", ".000Z")
        with Reader(folder.recordings, original) as reader:
            # This centred wide cut passes the samples through at their original rate.
            chosen_samples = reader.read(308_640, 586_418).astype("<c8").tobytes()
        archive = client.get(selected)
        assert archive.status_code == 200
        chosen = read_cut(archive.content, 250_000, 586_418, 240_000, iq=chosen_samples)
        assert chosen["core:datetime"].endswith("T00:00:01.234Z")

        archive = client.get(narrow)
        assert archive.status_code == 200
        full = read_cut(archive.content, 8000, 7201, 5000)
        assert full["core:datetime"] == whole_start
