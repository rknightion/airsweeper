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


def test_telemetry_with_louder_short_bursts():
    from scipy import signal

    rng = np.random.default_rng(107)
    rate = 150000
    wave = signal.resample_poly(srd.telemetry(rng, sequence=5), rate, 387240)
    noise = 0.035 * (rng.normal(size=rate) + 1j * rng.normal(size=rate))
    for start in (0.251, 0.551):
        i = round(rate * start)
        noise[i : i + 900] += np.exp(2j * np.pi * 10000 * np.arange(900) / rate)

    def read(samples):
        return list(listen_sensors.read(samples, rate, "telemetry-crc8"))

    x = noise.copy()
    i = rate // 4
    x[i : i + len(wave)] += 0.15 * wave
    [row] = read(x)
    assert row[2]["sequence"] == 5
    assert row[0] == pytest.approx(0.278, abs=0.002)
    assert not read(noise)
    assert not read(rng.permutation(x))
    assert not read(x * np.exp(2j * np.pi * 0.41 * np.arange(len(x))))
    assert read(wave)[0][2]["frame_hex"] == row[2]["frame_hex"]
    bad = signal.resample_poly(srd.telemetry(rng, bad=True), rate, 387240)
    assert not read(bad)


def test_tyre_pass_keeps_only_checked_unprotected_tyres(monkeypatch):
    class Result:
        stdout = b"""
{"model":"BMW-GEN5","mic":"CRC"}
{"model":"Toyota","mic":"CRC"}
{"model":"Toyota"}
{"model":"Toyota","mic":"CRC","encrypted":1}
{"model":"BMW-GEN5","mic":"CRC","protected":1}
{"model":"Citroen","mic":"CRC"}
{"model":"Schrader-Motorcycle","mic":"CRC"}
{"model":"Elster-PowerMeter","mic":"CRC"}
"""

    monkeypatch.setattr(listen_sensors.subprocess, "run", lambda *_, **kw: Result())
    samples = np.ones(10000, complex)

    def models(mode):
        return [v["model"] for _, _, v in listen_sensors.read(samples, 250000, mode)]

    assert models("sensor-rtl433") == ["BMW-GEN5", "Toyota"]
    assert models("tyre-rtl433") == ["Toyota"]
    samples[2500:3875] = 10
    rows = list(listen_sensors.read(samples, 250000, "tyre-rtl433"))
    assert [row[2]["model"] for row in rows] == ["Toyota", "BMW-GEN5"]
    assert rows[1][0] == pytest.approx(0.010)


def test_scanned_checks_need_independent_evidence(monkeypatch):
    import json

    def read(*events):
        class Result:
            stdout = b"\n".join(json.dumps(event).encode() for event in events)

        monkeypatch.setattr(listen_sensors.subprocess, "run", lambda *_, **kw: Result())
        return [
            v for _, _, v in listen_sensors.read(np.ones(2000, complex), 250000, "sensor-rtl433")
        ]

    one = {
        "model": "Elster-PowerMeter",
        "mic": "CRC",
        "id": "101",
        "flags": 0,
        "dst": "8",
        "time": 0.7,
        "data_raw": "ab" * 18,
    }
    two = {**one, "time": 0.8}
    assert not read(one)
    assert not read(one, one, {**two, "id": "102"}, {**two, "encrypted": 1}, {**two, "mic": None})
    assert len(read(one, two)) == 2
    beacon = {**one, "flags": 8, "dst": "0", "data_raw": "00" * 30}
    assert len(read(beacon)) == 1
    for change in ({"flags": 0}, {"dst": "2"}, {"data_raw": "00" * 29}):
        assert not read({**beacon, **change})
    other = {"model": "Elster-PowerMeter2", "mic": "CRC", "id": "303", "time": 0.9}
    assert not read(other)
    assert len(read(other, {**other, "time": 1.1})) == 2
    tag = {"model": "CTT-Tag", "mic": "CRC", "id": 12, "time": 0.75}
    assert not read(tag, {**tag, "time": 0.91, "id": 13})
    assert len(read(tag, {**tag, "time": 0.91})) == 2
    truck = {"model": "Truck", "mic": "CHECKSUM", "pressure_kPa": 1200, "wheel": 6}
    assert len(read(truck)) == 1
    assert not read({**truck, "pressure_kPa": 1201})
    assert not read({**truck, "wheel": 7})
    assert len(read({**truck, "wheel": 0, "pressure_kPa": 0})) == 1


def test_short_clip_native_retry_keeps_each_checked_packet_once(monkeypatch):
    from types import SimpleNamespace

    def run(command, **kwargs):
        if command[command.index("-s") + 1] == "1000000":
            # The first transmission survives resampling and padding.
            return SimpleNamespace(stdout=b'{"time":0.61,"model":"Toyota","mic":"CRC"}')
        assert len(kwargs["input"]) == 4 * 25000
        return SimpleNamespace(
            stdout=b"""
{"time":0.002,"model":"Toyota","mic":"CRC"}
{"time":0.021,"model":"Toyota","mic":"CRC"}
{"time":0.025,"model":"Toyota","mic":"CRC","protected":true}
{"time":0.027,"model":"Elster-PowerMeter","mic":"CRC","id":10}
{"time":0.028,"model":"Citroen","mic":"CRC"}
{"time":0.029,"model":"Abarth-124Spider","mic":"CRC"}
{"time":0.031,"model":"Toyota","mic":"CRC","freq1":100.08,"freq2":100.18}
"""
        )

    monkeypatch.setattr(listen_sensors, "run_program", run)
    samples = np.ones(25000, np.complex64)
    rows = list(listen_sensors.read(samples, 500000, "sensor-rtl433"))
    assert [data["model"] for _, _, data in rows] == ["Toyota", "Toyota", "Abarth-124Spider"]
    assert [t for t, _, _ in rows] == pytest.approx([0.01, 0.021, 0.029])
    assert len(list(listen_sensors.read(np.tile(samples, 4), 500000, "sensor-rtl433"))) == 1
