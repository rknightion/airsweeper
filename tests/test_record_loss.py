"""Record generated samples through the CLI and read the saved loss information."""

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from airsweeper import sources
from airsweeper.catalogue import Catalogue
from airsweeper.cli import main
from airsweeper.sigmf import read_meta
from airsweeper.sources.base import Capture, RadioInfo
from airsweeper.storage import Folder
from airsweeper.synth.scene import mix


class Lossy:
    def __init__(self, losses: tuple[tuple[int, int], ...]) -> None:
        self.losses = losses  # shortfall in the file, and drops reported by the source
        self.captures = 0

    def describe(self) -> RadioInfo:
        return RadioInfo("synthetic", 24_000_000, 100_000_000, (500_000,), 0.8, (0.0,), "cf32_le")

    def capture(
        self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
    ) -> Capture:
        short, dropped = self.losses[min(self.captures, len(self.losses) - 1)]
        self.captures += 1
        duration = seconds - short / rate_hz
        iq = mix([], centre_hz, rate_hz, duration, np.random.default_rng(self.captures))
        iq.astype("<c8", copy=False).tofile(path)
        return Capture(
            iq.size, dropped, datetime(2026, 1, 1, tzinfo=UTC), seconds, ((50, dropped),)
        )

    def close(self) -> None:
        pass


def record_with_losses(folder: Folder, losses: tuple[tuple[int, int], ...]) -> int:
    folder.config.write_text(
        """[storage]
reserve_gb = 0.0
[[radio]]
label = "synthetic"
driver = "synthetic"
gain = 0.0
[[pass]]
name = "sample-loss"
ranges_mhz = [[50.0, 50.1]]
seconds = 0.2
""",
        encoding="utf-8",
    )
    source = Lossy(losses)
    with pytest.MonkeyPatch.context() as seam:
        seam.delenv(sources.FOUND, raising=False)
        seam.setenv("OTEL_SDK_DISABLED", "true")
        seam.setattr(sources, "open_source", lambda radio: source)
        assert main(["record", "--data", str(folder.root)]) == 0
    return source.captures


@pytest.mark.parametrize(
    ("losses", "tries", "saved"),
    [
        pytest.param(((0, 20),), 1, (100_000, 20), id="tiny-drop"),
        pytest.param(((50, 50),), 1, (99_950, 50), id="at-limit"),
        pytest.param(((50, 90), (51, 50), (90, 20)), 3, (99_949, 50), id="over-limit"),
    ],
)
def test_recording_retries_according_to_sample_loss(
    tmp_path: Path, losses: tuple[tuple[int, int], ...], tries: int, saved: tuple[int, int]
) -> None:
    folder = Folder(tmp_path)
    assert record_with_losses(folder, losses) == tries
    (path,) = folder.recordings.glob("*.sigmf-meta")
    meta = read_meta(path)
    assert (meta.samples, meta.dropped) == saved
    assert meta.gaps == ((50, saved[1]),)
    assert (folder.recordings / meta.file).stat().st_size == saved[0] * meta.sample_bytes
    catalogue = Catalogue(folder.catalogue, readonly=True)
    try:
        (row,) = catalogue.rows("SELECT name, dropped FROM recording")
        assert (row["name"], row["dropped"]) == (meta.name, saved[1])
    finally:
        catalogue.close()
