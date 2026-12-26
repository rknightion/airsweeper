"""SRD pulse edges keep the centring and padding of the boxcar filter."""

import numpy as np
import pytest
from numpy.typing import NDArray

from airsweeper.channel import Channel
from airsweeper.detectors.srd import _pulses
from airsweeper.model import Candidate, Span
from airsweeper.synth.srd import ook_wave

RATE = 100_000  # the OOK fixture's sample rate


def _channel(iq: NDArray[np.complex64]) -> Channel:
    spans = (Span(0, iq.size / RATE),)
    candidate = Candidate(0, -5500, 5500, 0, 15.0, -20.0, 1.0, spans)
    return Channel(candidate, RATE, iq, spans, noise_power=0.001)


@pytest.mark.parametrize("size", [1, 6, 15, 30])
def test_boxcar_preserves_ook_edges(size: int) -> None:
    # Cut into the first pulse so an offset at the left edge cannot cancel out.
    iq = ook_wave(np.random.default_rng(1), 1.0)[5008:]
    iq = iq * np.complex64(0.8 + 0.6j)
    reference = np.convolve(iq, np.full(size, 1 / size, np.float32), "same").astype(np.complex64)
    expected = _pulses(_channel(reference), 0.0)
    actual = _pulses(_channel(iq), size / RATE)
    assert expected is not None and actual is not None
    np.testing.assert_array_equal(actual[0], expected[0])
    np.testing.assert_array_equal(actual[1], expected[1])


def test_cut_shorter_than_smoothing_window_has_no_pulse_train() -> None:
    iq = ook_wave(np.random.default_rng(1), 1.0)[5008:5020]
    assert _pulses(_channel(iq), 30 / RATE) is None
