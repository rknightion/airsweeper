"""Receiver images of synthetic FM with RDS metadata, without speech or programme content."""

from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray
from scipy import signal

from airsweeper.catalogue import Analysis
from airsweeper.examine import Examiner
from airsweeper.model import Certainty
from airsweeper.sigmf import Reader
from airsweeper.synth import broadcast, generators
from airsweeper.synth.base import Bits, bits_of, crc
from airsweeper.synth.scene import Placement, mix, write_scene

CENTRE = 100_000_000
OFFSET = 600_000
RATE = 2_400_000


def _stimulus(rng: np.random.Generator, count: int) -> NDArray[np.float64]:
    """Band-limited noise, independent for each generated multiplex."""
    taper = signal.butter(4, [500, 12_000], "bandpass", fs=48_000, output="sos")
    noise = signal.sosfilt(taper, rng.standard_normal(count))
    return np.tanh(noise / noise.std())


def _metadata_bits(count: int) -> Bits:
    """Repeat a type 1A RDS group, without station name or radio text groups."""
    words = []
    for value, offset in zip((0xFACE, 0x1000, 0, 0), broadcast.OFFSETS, strict=True):
        data = bits_of(value, 16)
        check = crc(data, broadcast.CHECK_POLYNOMIAL, 10) ^ offset
        words.append(np.concatenate([data, bits_of(check, 10)]))
    group = np.concatenate(words)
    return np.tile(group, (count + group.size - 1) // group.size)[:count]


def _analyse_scene(folder: Path, below_db: int, mirror: bool) -> Analysis:
    rds = generators()["rds"]
    places = [Placement(rds, CENTRE + OFFSET, 65)]
    if not mirror:
        places.append(Placement(rds, CENTRE - OFFSET, 65 - below_db))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(broadcast, "_programme", _stimulus)
        patch.setattr(broadcast, "_rds_bits", _metadata_bits)
        iq = mix(places, CENTRE, RATE, 2.0, np.random.default_rng(12), noise_rms=0.0007)
    if mirror:
        iq += np.complex64(1j * 10 ** (-below_db / 20)) * iq.conj()
    meta = write_scene(folder, "mirror", iq, CENTRE, RATE)
    with Reader(folder, meta) as reader:
        return Examiner(reader, only=["artefacts", "broadcast-fm"]).run()


@pytest.mark.parametrize(("below_db", "mirror"), [(30, True), (40, True), (30, False)])
def test_only_conjugate_fm_is_named_image(tmp_path: Path, below_db: int, mirror: bool) -> None:
    analysis = _analyse_scene(tmp_path, below_db, mirror)
    assert not analysis.errors
    strong, weak = (
        min(analysis.observations, key=lambda o: abs(o.candidate.centre_hz - hz))
        for hz in (CENTRE + OFFSET, CENTRE - OFFSET)
    )
    assert abs(strong.candidate.centre_hz - (CENTRE + OFFSET)) < 30_000
    assert abs(weak.candidate.centre_hz - (CENTRE - OFFSET)) < 30_000
    for observation in (strong, weak):
        assert any(
            f.evidence and f.evidence.type == "rds" and f.evidence.certainty == Certainty.DECODED
            for f in observation.findings
        )
    assert (strong.named.type, strong.named.certainty) == ("rds", Certainty.DECODED)
    assert weak.named.type == ("image" if mirror else "rds")
    assert weak.named.certainty == (Certainty.MEASURED if mirror else Certainty.DECODED)
    assert any(
        f.evidence
        and f.evidence.type == "image"
        and f.evidence.certainty == (Certainty.MEASURED if mirror else Certainty.LIKELY)
        for f in weak.findings
    )
