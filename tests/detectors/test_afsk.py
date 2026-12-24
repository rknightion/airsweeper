"""Generated calls and sonde packets with interference outside their audio band."""

import numpy as np
import pytest
from scipy import signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.detectors.dsc import DscVhf
from airsweeper.detectors.sondes import Sondes
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.synth.base import fm
from airsweeper.synth.dsc import dsc_vhf
from airsweeper.synth.sondes import imet4


@pytest.mark.parametrize("rate", [25000, 48000, 50000])
@pytest.mark.parametrize(
    ("make", "reader", "kind", "field"),
    [(dsc_vhf, DscVhf(), "dsc-vhf", "calls"), (imet4, Sondes(), "imet", "frames")],
)
def test_out_of_band_interference(rate, make, reader, kind, field):
    rng = np.random.default_rng(4)
    iq = make(rng, 3)
    hz = np.angle(iq[1:] * iq[:-1].conj()) * (48000 / (2 * np.pi))
    wanted = signal.resample_poly(0.6 * hz, rate, 48000)
    interferer = 4500 * np.sin(2 * np.pi * 6000 / rate * np.arange(wanted.size))

    def read(audio):
        spans = (Span(0, audio.size / rate),)
        candidate = Candidate(0, -10000, 10000, 0, 20, -30, 1, spans)
        channel = Channel(candidate, rate, fm(audio, rate), spans, 0.0001)
        return list(reader.examine(channel, Context(0, rate, channel.seconds)))

    (clean,) = read(wanted)
    assert clean.type == kind and clean.certainty == Certainty.DECODED
    assert clean.facts[field] > 0
    assert read(wanted + interferer) == [clean]
    assert not read(interferer)
    assert not read(rng.permutation(wanted))
