"""What the receiver makes itself."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from airsweeper.examine import Examiner
from airsweeper.model import Certainty
from airsweeper.sigmf import Reader
from airsweeper.synth import generators
from airsweeper.synth.base import Generator, tdma
from airsweeper.synth.scene import Placement, mix, write_scene
from tests.harness import analyse

CENTRE = 433_000_000


def test_centre_spike_only_at_the_centre() -> None:
    carrier = generators()["carrier"]
    placed = [Placement(carrier, CENTRE, 25.0), Placement(carrier, CENTRE + 90_000, 25.0)]
    found = analyse(placed, CENTRE, 2.0, detectors=["artefacts"])
    assert [o.named.type for o in found] == ["centre-spike", None]


def test_image_switches_with_its_original(tmp_path: Path) -> None:
    def make(rng: np.random.Generator, seconds: float) -> np.ndarray:
        carrier = np.ones(round(seconds * 48_000), np.complex64)
        return tdma(carrier, 48_000, 0.12, 0.31)

    keyed = Generator("keyed", 48_000, 2000, (0, 0), make)
    rng = np.random.default_rng(2)
    iq = mix([Placement(keyed, CENTRE + 300_000, 50.0)], CENTRE, 2_400_000, 3.0, rng)
    iq = iq + 0.02 * np.conj(iq)  # unequal I and Q, 34 dB down
    meta = write_scene(tmp_path, "image", iq.astype(np.complex64), CENTRE, 2_400_000)
    with Reader(tmp_path, meta) as reader:
        found = Examiner(reader, only=["artefacts"]).run().observations
    named = {o.candidate.centre_hz > CENTRE: o.named for o in found}
    assert named[True].type is None
    assert named[False].type == "image"


def test_overload_is_reported(tmp_path: Path) -> None:
    rng = np.random.default_rng(2)
    carrier = Placement(generators()["carrier"], CENTRE + 300_000, 60.0)
    iq = mix([carrier], CENTRE, 2_400_000, 1.0, rng, noise_rms=0.05)
    meta = write_scene(tmp_path, "loud", iq, CENTRE, 2_400_000)
    with Reader(tmp_path, meta) as reader:
        analysis = Examiner(reader, only=["artefacts"]).run()
    assert analysis.clip > 0.1
    names = {o.named.type: o.named.certainty for o in analysis.observations}
    assert names["overload"] >= Certainty.LIKELY


def test_the_skirt_of_a_strong_signal_is_not_a_signal() -> None:
    strong, weak = generators()["tetra-down"], generators()["carrier"]
    centre = 393_000_000
    seen = analyse(
        [Placement(strong, centre + 100_000, 45.0), Placement(weak, centre + 130_000, 15.0)],
        centre,
        2.0,
        detectors=["artefacts"],
    )
    near = [o for o in seen if abs(o.candidate.centre_hz - centre - 130_000) < 3000]
    assert [o.named.type for o in near] == ["spill"]
