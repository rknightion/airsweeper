import shutil

import numpy as np
import pytest

from airsweeper import listen_home
from airsweeper.synth.srd import GENERATORS


@pytest.mark.parametrize("mode", listen_home.MODES)
def test_home(mode):
    if mode == "x3d" and not shutil.which("rtl_433"):
        pytest.skip("requires rtl_433")
    g = next(g for g in GENERATORS if g.type == mode)
    x = g.make(np.random.default_rng(7), 1)
    rate = int(g.rate_hz)

    def run(y):
        return list(listen_home.read(y, rate, mode))

    noise = np.random.default_rng(28).normal(size=len(x)) * 0.001
    rows = run(x + noise)
    assert rows and all(row[2]["parties"] for row in rows)
    assert not run(noise)
    assert not run(x * np.exp(2j * np.pi * 0.45 * np.arange(len(x))) + noise)


def test_zone_records():
    data = {"opcode": "30c9", "body_hex": "01083402ff38037fff"}
    assert [v["value"] for v in listen_home.temperatures(data)] == [21, -2]
    assert not listen_home.temperatures(dict(data, body_hex="0108"))


def test_weak_r2():
    from scipy import signal

    from airsweeper.synth.srd import zwave_burst

    rate = 250000
    rng = np.random.default_rng(10)
    wave = signal.resample_poly(np.pad(zwave_burst(rng, "R2"), (4000, 4000)), 5, 8)
    noise = rng.normal(size=wave.size) + 1j * rng.normal(size=wave.size)
    iq = wave * np.exp(2j * np.pi * 8100 * np.arange(wave.size) / rate) + 0.45 * noise
    # The generator sends an S2 command and a clear acknowledgement.
    assert len(list(listen_home.frames(iq, rate, "zwave"))) == 2
    rows = list(listen_home.read(iq, rate, "zwave"))
    assert len(rows) == 1 and rows[0][2]["frame_type"] == 3
    assert all(check == "XOR-8" and data["variant"] == "R2" for _, check, data in rows)
