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


def test_coherent_repeats():
    from airsweeper.synth import cc50

    sample = np.trim_zeros(cc50.make(np.random.default_rng(7), 0.1))
    x = np.pad(np.tile(sample, 2), 12000)
    first, second = listen_srd.read(x, 400000, "cc-50000")
    assert first[2] == second[2]
    assert second[0] - first[0] == pytest.approx(len(sample) / 400000, abs=0.0001)


@pytest.mark.parametrize("offset", [-500, 0, 500])
def test_paired_2400_at_bank_rate(offset):
    from airsweeper.listen_devices import packets
    from airsweeper.synth import scene, srd

    rate = 250000
    rng = np.random.default_rng(7)
    iq = np.zeros(rate, dtype="c8")
    for start in (0.1, 0.4, 0.8):
        frame = scene.resample(srd.paired_slow(rng), 384000, rate)
        at = round(rate * start)
        iq[at : at + len(frame)] = frame
    iq *= 0.8 * np.exp(2j * np.pi * offset * np.arange(rate) / rate)
    rows = list(packets(iq, rate, "paired-2400"))
    assert [r[0] for r in rows] == pytest.approx([0.1, 0.4, 0.8], abs=0.0005)
    assert all(r[1] == "sum8" for r in rows)
    noise = scene.mix([], 0, rate, 1, rng)
    shifted = iq * np.exp(2j * np.pi * 0.455 * np.arange(rate))
    assert not list(packets(noise, rate, "paired-2400"))
    assert not list(packets(shifted + noise, rate, "paired-2400"))
