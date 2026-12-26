"""Keep the sample stream to rtl_433 identical to complex resampling."""

import subprocess

import numpy as np
import pytest
from scipy.signal import resample_poly

from airsweeper.listen_fields import packets
from airsweeper.synth import sensors
from airsweeper.synth.scene import resample


def _pcm(iq, padding):
    scale = 28000 / float(np.max(np.abs(iq)))
    interleaved = np.column_stack((iq.real, iq.imag)).astype(np.float32)
    payload = (interleaved * scale).astype("<i2").tobytes()
    silence = bytes(4 * padding)
    return silence + payload + silence


@pytest.mark.parametrize(
    ("rate", "count", "dtype", "stride", "native"),
    [
        pytest.param(250_000, 25_000, np.complex64, 1, False, id="100ms"),
        pytest.param(192_000, 7_681, np.complex64, 2, True, id="strided-fractional-short"),
        pytest.param(500_000, 1, np.complex64, 1, True, id="one-sample"),
        pytest.param(500_000, 50_000, np.complex128, 1, False, id="double-precision"),
        pytest.param(1_000_000, 7_681, np.complex64, 1, False, id="already-at-target"),
    ],
)
def test_sensor_pcm_matches_complex_reference(monkeypatch, rate, count, dtype, stride, native):
    wave = resample(sensors.weather(np.random.default_rng(73)), sensors.RATE, rate)
    iq = np.resize(wave, count).astype(dtype)
    if stride != 1:
        iq = np.repeat(iq, stride)[::stride]
    expected = [(1_000_000, _pcm(resample_poly(iq, 1_000_000, rate), 600_000))]
    if native:
        expected.append((rate, _pcm(iq, 0)))
    sent = []

    def receive(cmd, *, input, **_):
        assert cmd[0] == "rtl_433"
        assert cmd[cmd.index("-r") + 1] == "cs16:-"
        sent.append((int(cmd[cmd.index("-s") + 1]), input))
        return subprocess.CompletedProcess(cmd, 0, b"")

    monkeypatch.setattr(subprocess, "run", receive)
    assert list(packets(iq, rate, "sensor-rtl433")) == []
    assert len(sent) == len(expected)
    for (actual_rate, actual_bytes), (expected_rate, expected_bytes) in zip(
        sent, expected, strict=True
    ):
        assert actual_rate == expected_rate
        assert actual_bytes == expected_bytes
