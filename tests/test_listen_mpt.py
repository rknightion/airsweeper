"""MPT 1327 control and traffic, using independent synthetic check bits."""

import numpy as np

from airsweeper import listen_fields as fields
from airsweeper.synth import trunking


def test_control_and_traffic():
    rng = np.random.default_rng(5)
    frames = list(fields.narrow(trunking.make_mpt1327(rng, 2), 48000, "mpt"))
    assert len(frames) >= 16
    assert all(
        row["message"] == "ALH" and row["channel_low"] == 5 and row["wait"] == 2
        for _, _, row in frames
    )
    assert sum(row.get("control_system") == 0x1ABC for _, _, row in frames) >= 15
    traffic = list(fields.narrow(trunking.mpt_traffic(rng, False), 48000, "mpt"))
    assert len(traffic) == 5
    assert all(row["variant"] == "traffic" and "system" not in row for _, _, row in traffic)
    assert not list(fields.narrow(trunking.mpt_traffic(rng, True), 48000, "mpt"))


def test_ack_and_damaged_word():
    data = (
        (1 << 47)
        | (3 << 40)
        | (5 << 27)
        | (1 << 26)
        | (1 << 21)
        | (2 << 18)
        | (6 << 5)
        | (1 << 4)
        | 7
    )
    word = data << 16 | trunking.mpt_checks(data)
    row = fields.mpt_word(word, False)
    assert row and row["message"] == "ACKQ" and row["qualifier"] == 1
    assert (row["prefix"], row["ident1"], row["ident2"], row["n"]) == (3, 5, 6, 7)
    assert fields.mpt_word(word ^ 1, False) is None


def test_dispatch_keeps_measurements_separate(monkeypatch):
    from types import SimpleNamespace

    from airsweeper import listen_readers

    iq = np.zeros(1, dtype="c8")

    def events(*args):
        yield 0, None, {"certainty": "measured"}
        yield 1, "CRC", {"encrypted": True}
        yield 2, "CRC", {"protected": True}
        yield 3, "CRC", {"type": "example"}

    module = SimpleNamespace(NAME="sample", read=events)
    monkeypatch.setattr(fields, "reader", lambda mode: module)
    monkeypatch.setitem(fields.MEASUREMENT_READERS, "sample", "sample")
    assert list(fields.packets(iq, 48000, "sample")) == [(0, None, {"certainty": "measured"})]
    assert list(fields.packets(iq, 48000, "checked")) == [(3, "CRC", {"type": "example"})]
    assert not set(listen_readers.NARROW_MODES).intersection(fields.MEASUREMENT_READERS)


def test_optional_measurement_registry(monkeypatch):
    import runpy

    from airsweeper import listen_readers

    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    registry = runpy.run_path(listen_readers.__file__)
    measured = registry["MEASUREMENT_READERS"]
    for mode in ("repeated-ppm", "fsk-30000", "fsk-2504"):
        assert measured[mode] == "listen_pulses"
    assert measured["eurochron"] == "listen_sensors"
    assert registry["PACKET_READERS"]["cc-50000"] == "listen_srd"
    assert "cc-50000" not in measured
    assert not set(registry["NARROW_MODES"]).intersection(measured)
