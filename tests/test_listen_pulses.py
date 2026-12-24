"""Structural matches are observations even on a clean channel."""

import numpy as np
import pytest

from airsweeper import listen_pulses
from airsweeper.synth import pulses, srd


@pytest.mark.parametrize("bits", [24, 36, 0, 128])
def test_observations(bits):
    rng = np.random.default_rng(7)
    if bits == 128:
        mode = "fsk-2504"
        gen = next(g for g in srd.GENERATORS if g.type == mode)
        rate = int(gen.rate_hz)
        x = gen.make(rng, 1.0)
    elif bits:
        mode = "repeated-ppm"
        x, rate = pulses.ppm(rng, bits, 3)
        assert not list(listen_pulses.read(pulses.ppm(rng, bits, 2)[0], rate, mode))
    else:
        mode = "fsk-30000"
        x, rate = pulses.fsk(rng, 25)
        assert not list(listen_pulses.read(pulses.fsk(rng, 28)[0], rate, mode))
    noise = 0.001 * (rng.normal(size=len(x)) + 1j * rng.normal(size=len(x)))
    rows = list(listen_pulses.read(x + noise, rate, mode))
    assert rows
    for t, check, row in rows:
        assert t >= 0 and check is None and row["certainty"] == "measured"
        assert row.get("row_bits", row.get("frame_bits", row.get("length"))) == (bits or 25)
    assert not list(listen_pulses.read(noise, rate, mode))
    assert not list(
        listen_pulses.read(x * np.exp(2j * np.pi * 0.455 * np.arange(len(x))) + noise, rate, mode)
    )


def test_pattern_below_another_burst():
    gen = next(g for g in srd.GENERATORS if g.type == "fsk-2504")
    x = gen.make(np.random.default_rng(7), 1.0)
    rate = int(gen.rate_hz)
    mixture = np.concatenate([np.full(rate // 100, 100 + 0j), np.zeros(rate // 100), x])
    rows = list(listen_pulses.read(mixture, rate, "fsk-2504"))
    assert rows
    assert all(t >= 0.02 and check is None for t, check, _ in rows)
