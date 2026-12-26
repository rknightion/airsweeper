"""Local band plans through the commands and the page's read-only API."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from scipy.signal import firwin, lfilter
from starlette.testclient import TestClient

from airsweeper.cli import main
from airsweeper.config import load
from airsweeper.storage import Folder
from airsweeper.synth.base import IQ, Generator, unit
from airsweeper.synth.scene import Placement, mix, write_scene
from airsweeper.web.app import create_app

FIRST = """[[band]]
low_hz = 70_450_000
high_hz = 70_550_000
name = "Synthetic test band"
types = ["nfm-voice"]
"""
SECOND = """[[band]]
low_hz = 72_000_000
high_hz = 72_100_000
name = "Synthetic outside band"
"""
SETTINGS = """bandplan = "plans/local.toml"
[storage]
reserve_gb = 0
[[radio]]
label = "synthetic"
driver = "synthetic"
[[pass]]
name = "sample"
ranges_mhz = [[70, 71]]
seconds = 1
"""


def make_sample(folder: Path) -> None:
    """Write a generated narrow noise signal with no protocol or speech."""

    def noise(rng: np.random.Generator, seconds: float) -> IQ:
        white = rng.standard_normal((round(seconds * 48_000), 2), dtype=np.float32)
        iq = white.view(np.complex64)[:, 0]
        return unit(lfilter(firwin(65, 5_000, fs=48_000), [1], iq))

    at, centre, rate = 70_480_000, 70_580_000, 480_000
    generator = Generator("test-noise", 48_000, 10_000, (0, 0), noise)
    iq = mix([Placement(generator, at, 27)], centre, rate, 1.5, np.random.default_rng(1))
    write_scene(folder, "sample", iq, centre, rate)


def test_check_and_plan_show_local_ranges(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = Folder(tmp_path / "data")
    settings = tmp_path / "other.toml"
    settings.write_text(SETTINGS, encoding="utf-8")
    plan = folder.root / "plans" / "local.toml"
    plan.parent.mkdir(parents=True)
    plan.write_text(SECOND + FIRST, encoding="utf-8")
    options = ["--data", str(folder.root), "--config", str(settings)]

    assert main(["check-bandplan", *options]) == 0
    checked = capsys.readouterr().out
    assert str(plan) in checked
    assert checked.index("70450000 to 70550000 Hz: Synthetic test band") < checked.index(
        "72000000 to 72100000 Hz: Synthetic outside band"
    )
    assert main(["plan", *options]) == 0
    planned = capsys.readouterr().out
    assert "Synthetic test band" in planned
    assert "Synthetic outside band" not in planned
    assert not folder.catalogue.exists()


@pytest.mark.parametrize(
    ("contents", "reason"),
    [
        (None, "not found"),
        (b"\xff", "utf-8"),
        (b"[[band]", "line 1"),
        (b"band = []", "add at least one [[band]]"),
        (FIRST.replace("70_450_000", "true").encode(), "band #1.low_hz must be int"),
        (FIRST.replace("70_450_000", "70_560_000").encode(), "band #1: need 0 <= low_hz < high_hz"),
        (
            FIRST.replace("nfm-voice", "invented-type").encode(),
            "band #1: unknown type 'invented-type'",
        ),
        ((FIRST + "offset_hz = 20\n").encode(), "band #1: offset_hz needs a positive raster_hz"),
        ((FIRST + FIRST).encode(), "band #1 ('Synthetic test band') overlaps band #2"),
    ],
)
def test_broken_plan_explains_the_problem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], contents: bytes | None, reason: str
) -> None:
    plan = tmp_path / "broken.toml"
    if contents is not None:
        plan.write_bytes(contents)
    assert main(["check-bandplan", "--data", str(tmp_path), "--bandplan", str(plan)]) == 2
    error = capsys.readouterr().err
    assert str(plan) in error and reason in error
    assert "Traceback" not in error


def test_local_plan_reaches_analysis_children_and_the_page(tmp_path: Path) -> None:
    folder = Folder(tmp_path / "data")
    configured = folder.root / "plans" / "local.toml"
    configured.parent.mkdir(parents=True)
    folder.config.write_text(SETTINGS, encoding="utf-8")
    configured.write_text(SECOND, encoding="utf-8")
    override = tmp_path / "override.toml"
    override.write_text(FIRST, encoding="utf-8")
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    make_sample(incoming)
    options = ["--data", str(folder.root)]

    assert main(["import", *options, str(incoming)]) == 0
    assert main(["analyse", *options, "--once", "--bandplan", str(override)]) == 0
    configured.write_text(FIRST, encoding="utf-8")

    with TestClient(create_app(folder, load(folder.config)), base_url="http://127.0.0.1") as page:
        bands = page.get("/api/bands").json()
        assert [(b["low_hz"], b["high_hz"], b["name"]) for b in bands["bands"]] == [
            (70_450_000, 70_550_000, "Synthetic test band")
        ]
        assert page.get("/api/status").json()["country"] != "generic"
        assert any(
            row["band"] == "Synthetic test band" and (row["hint"] or {}).get("id") == "nfm-voice"
            for row in page.get("/api/signals").json()["signals"]
        )
