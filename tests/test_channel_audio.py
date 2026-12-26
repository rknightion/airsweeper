"""FM and AM audio can be requested independently by detectors on a channel."""

import numpy as np

from airsweeper.channel import Channel
from airsweeper.model import Candidate, Span
from airsweeper.synth.scene import mix


def test_audio_requests_keep_their_own_samples() -> None:
    times = (Span(0.0, 0.1),)
    candidate = Candidate(0, -5000, 5000, 0, 0.0, 0.0, 1.0, times)

    def channel(seed: int) -> Channel:
        iq = mix([], 0, 25_000, times[0].seconds, np.random.default_rng(seed))
        return Channel(candidate, 25_000, iq, times, noise_power=0.0001)

    first, other = channel(1), channel(2)
    for demodulate in (Channel.audio_fm, Channel.audio_am):
        audio = demodulate(first, 8000)
        expected = audio.copy()
        audio.fill(0)
        np.testing.assert_array_equal(demodulate(first, 8000), expected)
        assert not np.array_equal(demodulate(other, 8000), expected)
        assert demodulate(first, 12_000).size == 1200
        np.testing.assert_array_equal(demodulate(first, 8000), expected)
