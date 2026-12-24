"""Exercise checked reads on generated channels."""

import numpy as np
import pytest

from airsweeper import listen_srd
from airsweeper.synth import cc50
from airsweeper.synth.srd import GENERATORS


def exercise(module, mode):
    gen = next(g for g in (*GENERATORS, *cc50.GENERATORS) if g.type == mode)
    rng = np.random.default_rng(7)
    rate = int(gen.rate_hz)
    x = gen.make(rng, 1.0)
    noise = (rng.normal(size=len(x)) + 1j * rng.normal(size=len(x))) * 0.001

    def run(y):
        return list(module.read(y, rate, mode))

    rows = run(x + noise)
    assert rows
    assert not run(noise)
    assert not run(x * np.exp(2j * np.pi * 0.455 * np.arange(len(x))) + noise)
    return rows


@pytest.mark.parametrize("mode", listen_srd.MODES)
def test_checked(mode):
    for delay, check, row in exercise(listen_srd, mode):
        assert delay >= 0 and check
        assert row["frame_hex"].endswith(row["body_hex"] + row["check_hex"])
