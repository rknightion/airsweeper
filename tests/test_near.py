"""A transmitter so close that it lifts the whole recording is still found where it is."""

import numpy as np

from airsweeper.examine import Examiner
from airsweeper.sigmf import Reader
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement, mix, write_scene

CENTRE = 868_000_000


def test_a_strong_burst_that_lifts_the_whole_slice(tmp_path) -> None:
    rng = np.random.default_rng(3)
    near = generators()["fsk-device"]
    placed = [
        Placement(near, CENTRE + 500_000, 55.0, start_s=at, seconds=0.1) for at in (0.5, 1.4, 2.6)
    ]
    iq = mix(placed, CENTRE, 2_400_000, 4.0, rng)
    # the receiver's own noise rises with the signal, 45 dB below it
    level = np.sqrt(np.convolve(np.abs(iq) ** 2, np.ones(500) / 500, "same"))
    noise = rng.standard_normal((iq.size, 2)) @ np.array([1, 1j])
    iq = (iq + 0.03 * level * noise).astype(np.complex64)
    iq /= 2 * np.abs(iq).max()
    meta = write_scene(tmp_path, "near", iq, CENTRE, 2_400_000)
    with Reader(tmp_path, meta) as reader:
        found = Examiner(reader, only=["artefacts"]).run().observations
    best = max(found, key=lambda o: o.candidate.peak_db).candidate
    assert abs(best.centre_hz - CENTRE - 500_000) < 20_000
    assert best.width_hz < 200_000
    assert not any(o.candidate.width_hz > 1_500_000 for o in found)
