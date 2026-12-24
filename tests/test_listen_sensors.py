import shutil

import numpy as np
import pytest

from airsweeper import listen_sensors
from airsweeper.synth import sensors, srd


def test_sensor_units():
    data = listen_sensors.typed(
        {
            "model": "example",
            "id": "001",
            "pressure_kPa": 225,
            "temperature_C": 14,
            "humidity": 41,
            "flags": 1,
        }
    )
    assert data["parties"][0]["value"] == "001"
    assert [v["unit"] for v in data["measurements"]] == ["kPa", "°C", "%"]


@pytest.mark.parametrize(
    "mode", ["telemetry-crc8", "toyota-tpms", "sensor-weather", "sensor-tyre", "sensor-meter"]
)
def test_read(mode):
    if mode != "telemetry-crc8" and not shutil.which("rtl_433"):
        pytest.skip("external rtl_433 needed")
    g = next(x for x in (*sensors.GENERATORS, *srd.GENERATORS) if x.type == mode)
    rate = int(g.rate_hz)
    rng = np.random.default_rng(7)
    x = g.make(rng, 1)
    noise = 0.001 * (rng.normal(size=x.size) + 1j * rng.normal(size=x.size))

    def run(y):
        return list(
            listen_sensors.read(y, rate, "sensor-rtl433" if mode.startswith("sensor-") else mode)
        )

    rows = run(x + noise)
    assert rows
    if mode == "telemetry-crc8":
        assert len(rows[0][2]["frame_hex"]) == 16
    else:
        assert rows[0][2]["parties"]
    assert not run(noise)
    assert not run(x * np.exp(2j * np.pi * 0.45 * np.arange(len(x))) + noise)


def test_unchecked_pulses(monkeypatch):
    class Result:
        stdout = b'{"model":"Eurochron-TH","temperature_C":22,"id":17}'

    monkeypatch.setattr(listen_sensors.subprocess, "run", lambda *_, **kw: Result())
    samples = np.ones(10000, complex)
    [(_, check, fields)] = listen_sensors.read(samples, 250000, "eurochron")
    assert check is None and fields["certainty"] == "measured"
    [(_, row)] = listen_sensors.observations(samples, 250000)
    assert not row["passed"] and row["decoded"]["measurements"][0]["unit"] == "°C"
