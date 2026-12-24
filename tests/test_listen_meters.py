import numpy as np
import pytest

from airsweeper import listen_meters
from airsweeper.synth import srd, telemetry


@pytest.mark.parametrize("mode", listen_meters.MODES)
def test_meters(mode):
    rng = np.random.default_rng(41)
    if mode == "wize-ld1200":
        x = np.pad(telemetry.wize(rng), (6000, 6000))
        rate = 48000
    else:
        gen = (
            srd.zigbee(checked=True)
            if mode == "zigbee-subghz"
            else next(g for g in srd.GENERATORS if g.type == mode)
        )
        x = gen.make(rng, 1)
        rate = int(gen.rate_hz)
    noise = 0.0001 * (rng.normal(size=len(x)) + 1j * rng.normal(size=len(x)))

    def run(y):
        return list(listen_meters.read(y, rate, mode))

    assert run(x + noise)
    assert not run(noise)
    assert not run(x * np.exp(2j * np.pi * 0.45 * np.arange(len(x))) + noise)


@pytest.mark.parametrize("layout", ["A", "B"])
def test_security_and_truncation(layout):
    b = bytearray(srd.mbus_frame(np.random.default_rng(4), layout))
    item = listen_meters.meter(bytes(b), layout)
    assert (
        item and item["security_mode"] == 5 and "frame_hex" not in item and "body_hex" not in item
    )
    b[-1] ^= 1
    partial = listen_meters.meter(bytes(b), layout)
    if layout == "A":
        assert partial and not partial["complete"] and len(partial["frame_hex"]) == 24
    else:
        assert partial is None
    b[1] ^= 1
    assert listen_meters.meter(bytes(b), layout) is None


def test_variable_data():
    # Three litres and two signed degrees below zero, followed by opaque bytes.
    b = bytes(
        srd.mbus_format_b(
            [
                0x44,
                1,
                2,
                3,
                4,
                5,
                6,
                7,
                8,
                0x78,
                0x2F,
                2,
                0x13,
                3,
                0,
                1,
                0x5B,
                254,
                15,
                2,
                0x13,
                9,
                0,
            ]
        )
    )
    item = listen_meters.meter(b, "B")
    assert item and [(m["unit"], m["value"]) for m in item["measurements"]] == [
        ("m³", 0.003),
        ("°C", -2),
    ]
    assert item["body_hex"].endswith("0f02130900")
