"""Broadcast timing and network fields from generated downlink bursts."""

import json
import sqlite3
from contextlib import closing

import numpy as np
from scipy.signal import resample_poly

from airsweeper import cli
from airsweeper.listen.tetra import blocks
from airsweeper.synth.scene import write_scene
from airsweeper.synth.tetra import make_down, make_up


def test_broadcast(tmp_path):
    iq = resample_poly(make_down(np.random.default_rng(1), 6), 2, 3)
    write_scene(tmp_path / "recordings", "demo", iq, 440000000, 48000)
    path = tmp_path / "out" / "listen.db"
    args = [
        "listen",
        "440",
        "--mode",
        "tetra-bsch",
        "--data",
        str(tmp_path),
        "--out",
        str(path.parent),
        "--database",
        str(path),
    ]
    assert cli.main(args) == 1
    assert not path.exists()
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
        with closing(sqlite3.connect(path)) as db:
            rows = db.execute(
                "select fields,raw from messages where protocol='tetra' and passed=1 order by utc"
            ).fetchall()
            assert 5 <= len(rows) <= 6
            offsets = []
            for fields, raw in rows:
                row = json.loads(fields)
                f = row["decoded"]
                assert f["parties"] == [
                    {"scheme": "tetra-network", "role": "network", "value": "999:13579"}
                ]
                assert f["frame"] == 18 and f["late_entry"] == 1
                assert len(raw) == 10 and raw[-1] & 15 == 0 and f["frame_bits"] == 76
                offsets.append(row["sample_offset"])
            assert min(np.diff(offsets)) > 45000


def test_no_broadcast():
    rng = np.random.default_rng(9)
    iq = resample_poly(make_down(rng, 3), 2, 3)
    assert not list(blocks(rng.permutation(iq)))
    assert not list(blocks((iq * np.exp(0.5j * np.pi * np.arange(len(iq)))).astype("c8")))
    assert not list(blocks(resample_poly(make_up(rng, 3), 2, 3)))


def test_clear_system_information():
    iq = resample_poly(make_down(np.random.default_rng(1), 3, sysinfo=True), 2, 3)
    rows = list(blocks(iq))
    sync = {at for at, f in rows if f["type"] == "sync"}
    # Match the stored BSCH timestamp plus the 94-symbol gap, including rounding.
    assert all(at - 251 in sync for at, f in rows if f["type"] == "sysinfo")
    info = [f for _, f in rows if f["type"] == "sysinfo"]
    assert len(info) >= 2
    assert info[0]["measurements"] == [{"name": "main_carrier", "unit": "Hz", "value": 403081250}]
    assert info[0]["voice"] and info[0]["location_area"] == 1234


def _downlink(text, size):
    data = np.array([int(b) for b in text.ljust(size, "0")], np.uint8)
    iq = resample_poly(make_down(np.random.default_rng(8), 2, broadcast=data), 2, 3)
    return [d for _, d in blocks(iq) if d["type"] != "sync"]


def test_access_define():
    bits = "100111010100010111101100011011010101010101010100"
    found = _downlink(bits, 124)
    assert len(found) > 10
    assert found[0]["access_code"] == 2 and found[0]["immediate"] == 10
    assert found[0]["subscriber_class"] == 43690
    assert found[0]["frame_bits"] == 48
    assert not _downlink(bits[:-3] + "000", 124)


def test_network_broadcast():
    # All-stations MAC-RESOURCE, BL-UDATA, MLE, D-NWRK-BROADCAST.
    body = "0000010101010000100100011010011101001"
    neighbour = "00111101010000011110111000100010011010010000000"
    size = (40 + len(body + neighbour) + 7) // 8
    header = "0010000" + f"{size:06b}" + "001"
    bits = header + "1" * 24 + body + neighbour
    found = _downlink(bits, 268)
    assert len(found) > 10
    assert found[0]["neighbours"][0]["carrier"] == 123
    assert found[0]["neighbours"][0]["location_area"] == 1234
    assert found[0]["frame_bits"] == size * 8
    assert not _downlink(bits[:4] + "01" + bits[6:], 268)
    assert not _downlink(bits[:16] + "0" + bits[17:], 268)


def test_access_assignment():
    from airsweeper.listen.tetra import _assign
    from airsweeper.synth.tetra import _scrambling, _turns

    # Matrix row one selects assigned access with a zero usage marker.
    word = np.array([int(b) for b in "100000000000001001101101100000"], np.uint8)
    cell = {"colour_code": 0, "parties": [], "frame": 18, "slot": 4}
    values = np.exp(0.25j * np.pi * _turns(word ^ _scrambling(30)))
    result = _assign(values, cell, 1)
    assert result is not None and result["frame"] == 1 and result["slot"] == 1
    assert result["header"] == 2 and result["downlink_marker"] == 0
    control = _assign(values, cell, 0)
    assert control is not None and "access_code_1" in control
    values[-1] *= -1
    assert _assign(values, cell, 0) is None


def test_other_network_broadcasts():
    def read(mle):
        body = "0000010101" + mle
        size = (40 + len(body) + 7) // 8
        return _downlink("0010000" + f"{size:06b}" + "001" + "1" * 24 + body, 268)

    channel = "0101" + "010001010010100000" + "01101"
    ext = read("0111" + "10001" + channel + "00000")
    assert ext[0]["type"] == "network-extension"
    assert ext[0]["classes"][0]["relative_power"] == 13
    assert ext[0]["classes"][0]["identifier"] == 5
    removal = read("11100011" + "100001" + "010111" + "000000")
    assert removal[0]["remove_ca"] == [{"identifier": 11, "remove_cell": True}]
    neighbour = "00001111" + "0" * 12 + "1" + "110" + "000011111111" + "0010100"
    da = read("11100000001" + "0000001001" + neighbour + "000000")
    assert da[0]["neighbours_da"][0]["carrier"] == 255
    assert da[0]["neighbours_da"][0]["load"] == 6
    assert not read("011110011" + channel)
    assert not read("1111111")


def test_broadcast_sds():
    def read(body, *, private=False, cipher=False):
        size = (40 + len(body) + 10 + 7) // 8
        header = ("0010010" if cipher else "0010000") + f"{size:06b}" + "001"
        address = "1" * 23 + str(int(not private))
        return _downlink(header + address + "0000010010" + body, 268)

    sender = "01" + f"{123:024b}"
    sds = "01111" + sender
    assert read("01000" + sender + "0" * 15 + "10")[0]["status"] == 1
    assert read(sds + "10" + "1" * 64 + "0")[0]["data_hex"] == "ff" * 8
    text = sds + "11" + f"{32:011b}" + "000000100000000101001111010010110"
    assert read(text)[0]["text"] == "OK"
    assert not read(text, private=True)
    assert not read(text, cipher=True)
    protected = read(sds + "11" + f"{16:011b}" + "10001000111111110")[0]
    assert protected["encrypted"] and "frame_hex" not in protected and "data_hex" not in protected
    assert not read(sds + "11" + "1" * 11)
