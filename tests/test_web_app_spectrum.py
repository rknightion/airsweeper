"""Drive the Spectrum and Unknown views with generated display data."""

import subprocess
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from airsweeper.catalogue import Catalogue
from airsweeper.config import Config
from airsweeper.storage import Folder
from airsweeper.synth import generators
from airsweeper.web import create_app


def test_web_app_spectrum() -> None:
    result = subprocess.run(
        ["node", Path(__file__).with_name("web_app_spectrum.mjs")],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_web_app_spectrum_endpoint_prefix(tmp_path: Path) -> None:
    folder = Folder(tmp_path)
    folder.make()
    width = round(generators()["carrier"].width_hz)
    stamp = "2000-01-01"
    catalogue = Catalogue(folder.catalogue)
    try:
        catalogue.db.execute("BEGIN")
        catalogue.db.executemany(
            "INSERT INTO signal (centre_hz, width_hz, certainty, first, last, visits,"
            " best_snr_db, disputed) VALUES (?, ?, 0, ?, ?, 1, 30, 0)",
            ((19_800_000 + i * 100, width, stamp, stamp) for i in range(5003)),
        )
        catalogue.db.commit()
        with TestClient(create_app(folder, Config()), base_url="http://localhost") as client:

            def page(offset: int) -> dict[str, Any]:
                response = client.get(
                    "/api/signals", params={"limit": 5000, "offset": offset, "prefix": 1}
                )
                assert response.status_code == 200
                body = response.json()
                assert "prefix" in body, "Signals endpoint did not return prefix checks"
                return body

            first, tail = page(0), page(5000)
            assert first["prefix"]["through"] == tail["prefix"]["before"]
            assert [row["id"] for row in first["signals"] + tail["signals"]] == list(range(1, 5004))

            # Move the last signal before the first without changing the count.
            catalogue.db.execute("UPDATE signal SET centre_hz = ? WHERE id = ?", (19_000_000, 5003))
            moved = page(5000)
            assert moved["total"] == tail["total"] == 5003
            assert moved["prefix"]["before"] != first["prefix"]["through"]
            fresh = page(0)
            assert fresh["prefix"]["through"] == moved["prefix"]["before"]
            assert [row["id"] for row in fresh["signals"] + moved["signals"]] == [
                5003,
                *range(1, 5003),
            ]
    finally:
        catalogue.close()
