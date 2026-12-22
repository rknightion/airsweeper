"""Generated scenes put every signal where it was asked for and nowhere else."""

from __future__ import annotations

import numpy as np
import pytest
from numpy.typing import NDArray

from airsweeper.synth.base import Generator
from airsweeper.synth.scene import Placement, mix


def _flat(rng: np.random.Generator, seconds: float) -> NDArray[np.complex64]:
    """Noise 1 MHz wide at 1.25 MS/s."""
    count = round(1_250_000 * seconds)
    spectrum = rng.standard_normal(count) + 1j * rng.standard_normal(count)
    spectrum[np.abs(np.fft.fftfreq(count, 1 / 1_250_000)) > 500_000] = 0
    iq = np.fft.ifft(spectrum)
    return (iq / np.sqrt(np.mean(np.abs(iq) ** 2))).astype(np.complex64)


@pytest.mark.parametrize("offset", [0, 600_000, 1_200_000, -1_400_000])
def test_a_signal_over_the_edge_does_not_fold_back(offset: int) -> None:
    wave = Generator("wide", 1_250_000, 1_000_000, (0, 0), _flat)
    iq = mix(
        [Placement(wave, 100_000_000 + offset, 30.0)],
        100_000_000,
        2_400_000,
        0.5,
        np.random.default_rng(1),
        tilt_db=0,
    )
    power = np.abs(np.fft.fft(iq)) ** 2 / iq.size
    hz = np.fft.fftfreq(iq.size, 1 / 2_400_000)
    noise = 0.01**2
    inside = np.abs(hz - offset) < 450_000
    outside = np.abs(hz - offset) > 550_000
    assert 10 * np.log10(power[inside].mean() / noise) == pytest.approx(30, abs=1)
    assert power[outside].mean() < 3 * noise
