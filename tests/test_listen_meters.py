import numpy as np
import pytest

from airsweeper import listen_devices, listen_fields, listen_meters
from airsweeper.synth import scene, srd, telemetry


@pytest.mark.parametrize("mode", listen_meters.MODES)
def test_meters(mode):
    rng = np.random.default_rng(41)
    if mode == "knx-rf":
        x = np.pad(srd.knx(), 6000)
        rate = 16 * 32768
    elif mode == "wize-ld1200":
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


@pytest.mark.parametrize("rate", [48000, 50000])
def test_wize_adjacent_carrier(rate):
    rng = np.random.default_rng(41)
    iq = scene.mix([], 0, rate, 4, rng)
    good = scene.resample(telemetry.wize(rng), 48000, rate)
    bad = scene.resample(telemetry.wize(rng, fault="crc"), 48000, rate)
    # Repeat the first packet across a window boundary. A preceding 50 ms
    # carrier on a neighbouring channel makes the wide envelope too long.
    for start, frame in [(0.2, good), (1.8, good), (3.1, bad)]:
        i = round(start * rate)
        iq[i : i + len(frame)] += frame
        if start > 1:
            n = rate // 20
            iq[i - n : i] += np.exp(2j * np.pi * 9000 * np.arange(n) / rate)

    for reader in (listen_fields, listen_devices):
        rows = list(reader.packets(iq, rate, "wize-ld1200"))
        assert [row[0] for row in rows] == pytest.approx([0.2, 1.8], abs=0.002)
        assert all(row[1] == "LDPC and CRC-8" for row in rows)
        assert rows[0][2]["frame_hex"] == rows[1][2]["frame_hex"]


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


def test_sun_mac():
    # 2015 data, compressed short addresses and a Wi-SUN unicast timing IE.
    header = bytes.fromhex("41 aa 37 34 12 02 00 06 00 05 15 01 04 11 22 33 80 3f")
    for bad in (False, True):
        wave = srd.zigbee_burst(
            np.random.default_rng(4), 35000, 0x904E, checked=True, bad=bad, mac=header + b"private"
        )
        rows = list(listen_devices.packets(np.pad(wave, 8000), 800000, "zigbee-subghz"))
        if bad:
            assert not rows
            continue
        [(_, check, row, _, _)] = rows
        assert check == "PSDU CRC-16/KERMIT"
        assert row["mac"]["sequence"] == 55
        assert row["mac"]["destination_pan"] == "1234"
        assert row["mac"]["source"] == "0006"
        assert [p["role"] for p in row["parties"]] == ["receiver", "sender"]
        assert row["wisun"] == {"frame_type": 4, "ufsi": 0x332211}
        assert row["header_hex"] == header.hex()
        assert "private" not in repr(row) and "frame_hex" not in row


def test_sun_mac_bounds():
    from airsweeper.listen_sun import header

    # Secured legacy frame. The header stops before the encrypted content and MIC.
    h = bytes.fromhex("49 98 11 12 34 56 78 42 00 0d 01 02 03 04 03")
    frame = h + b"private" + bytes(6)
    fields = header(frame)
    assert fields["mac"]["frame_counter"] == 0x04030201
    assert fields["mac"]["security_level"] == 5
    assert fields["header_hex"] == h.hex()
    assert not header(h + bytes(5))
    assert not header(bytes.fromhex("01 04 22 00 00"))
    assert not header(bytes.fromhex("01 22 22 05 15 01 00 00"))
    assert header(bytes.fromhex("02 00 03 00 00"))["mac"]["frame_type"] == "ack"


@pytest.mark.parametrize("mode", ["enocean", "knx-rf"])
def test_short_range_private(mode):
    rng = np.random.default_rng(22)
    if mode == "enocean":
        rate = 500000
        iq = srd.erp1()
        broken = srd.erp1(bad=True)
    else:
        rate = 32768 * 16
        iq = srd.knx()
        broken = srd.knx(bad=True)

    def receive(x):
        return list(listen_devices.packets(x, rate, mode))

    x = np.pad(iq, 6000)
    noise = (rng.normal(size=len(x)) + 1j * rng.normal(size=len(x))) * 0.002
    [(_, check, row, _, _)] = receive(x + noise)
    assert check and row["parties"][0]["role"] == "sender"
    if mode == "enocean":
        assert row["sender"] == "01020304" and row["rorg"] == 0xA5
        assert row["data_hex"] == "10203040" and row["status"] == 128
        [(_, check, _, _, _)] = receive(np.pad(srd.erp1(legacy=True), 6000))
        assert check == "ERP1 sum8"
    else:
        assert row["source"] == "1234" and row["destination"] == "5678"
        assert row["serial_or_domain"] == "010203040506"
        assert row["apci"] == 0x80 and row["tpci"] == 0
    assert not receive(np.pad(broken, 6000))
    assert not receive(noise)
    assert not receive(x * np.exp(2j * np.pi * 0.4 * np.arange(len(x))) + noise)
    assert not receive(rng.permutation(x))
