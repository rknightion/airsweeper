import numpy as np
import pytest

from airsweeper import listen_mesh
from airsweeper.synth.lora import packet


@pytest.mark.parametrize(
    ("sf", "bw", "sync", "mode"),
    [(5, 125000, 18, "lora"), (8, 62500, 18, "meshcore"), (9, 250000, 43, "meshtastic")],
)
def test_mesh(sf, bw, sync, mode):
    iq = np.pad(packet(list(range(20)), sf, bw, sync), (5000, 5000))
    rng = np.random.default_rng(2)
    noise = 0.001 * (rng.normal(size=len(iq)) + 1j * rng.normal(size=len(iq)))

    def run(x):
        return list(listen_mesh.read(x, 2 * bw, mode))

    rows = run(iq + noise)
    assert len(rows) == 1
    _, _, data = rows[0]
    assert data["payload_bytes"] == 20 and data["factor"] == sf and data["coding_rate"] == "4/5"
    assert data["payload_checked"]
    assert "body_hex" not in data
    assert not run(noise)
    assert not run(iq * np.exp(2j * np.pi * 0.45 * np.arange(len(iq))) + noise)


@pytest.mark.parametrize("factor", range(5, 13))
@pytest.mark.parametrize("coding", range(1, 5))
def test_explicit_body(factor, coding):
    body = b"<\xff\x01TEST>APRS:generated"
    x = packet(list(body), factor, 125000, 18, code_rate=coding)
    [(t, check, row)] = listen_mesh.read(np.pad(x, 6000), 250000, "lora")
    assert t >= 0 and check == "LoRa PHY CRC-16"
    assert row["body_hex"] == body.hex()
    assert row["parties"][0]["value"] == "TEST"


@pytest.mark.parametrize("sync", [43, 52])
def test_open_headers(sync):
    if sync == 43:
        data = bytes(range(16)) + b"hidden"
    else:
        data = bytes([0x40, 1, 2, 3, 4, 2, 7, 1, 2, 3, 6]) + b"hidden" + bytes(4)
    x = np.pad(packet(list(data), 9, 250000, sync), 5000)
    [(_, check, row)] = listen_mesh.read(x, 500000, "lora")
    assert check == "LoRa PHY CRC-16" and "hidden" not in repr(row)
    assert "body_hex" not in row
    if sync == 43:
        assert row["source"] == 0x07060504 and row["destination"] == 0x03020100
        assert row["packet_id"] == 0x0B0A0908 and "port" not in row
    else:
        assert row["device_address"] == 0x04030201 and row["counter_low16"] == 263
        assert row["port"] == 6 and not row["mic_checked"]


def test_bad_payload_check(monkeypatch):
    from airsweeper.synth import lora

    checksum = lora._checksum
    monkeypatch.setattr(lora, "_checksum", lambda data: [v ^ 1 for v in checksum(data)])
    x = np.pad(packet(list(range(20)), 9, 250000, 43), 5000)
    for a in [x, x[:-10000]]:
        [(_, check, row)] = listen_mesh.read(a, 500000, "lora")
        assert not row["payload_checked"] and "header" in check
        assert "source" not in row and "body_hex" not in row
