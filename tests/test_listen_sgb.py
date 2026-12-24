"""C/S T.018 Annex B example and synthetic, offline-only beacon channels."""

from datetime import UTC, datetime

import numpy as np
import pytest
from scipy.signal import resample_poly

from airsweeper import listen_sgb, listen_store
from airsweeper.listen import decode_channel
from airsweeper.listen.recordings import Cut
from airsweeper.listen_fields import packets

MODE = "beacon-406-sgb"
RATE = 153600
HZ = 406050000
# Annex B, 202-bit ground representation (two leading zeros) and 48 parity bits.
MESSAGE = int("0039823D32618658622811F0000000000003FFF004030680258", 16)
PARITY = int("010010010010101001001111110001010111101001001001", 2)
PREFIXES = (("80000108421284A1", "3F8358BAD030F231"), ("0F934A4D4CF3028D", "14973DC716CDE124"))


def word(data=MESSAGE):
    # Long division by the published polynomial, independent of the field decoder.
    poly = int("1110001111110101110000101110111110011110010010111", 2)
    value = data << 48
    while value.bit_length() > 48:
        value ^= poly << (value.bit_length() - 49)
    return np.array(list(f"{data:0202b}{value:048b}"), dtype="u1")


def waveform(bits, test=True):
    def chips(prefix, branch):
        series = list(map(int, f"{int(prefix, 16):064b}"))
        while len(series) < 38400:
            series.append(series[-23] ^ series[-5])
        data = np.r_[np.zeros(6400), np.repeat(branch, 256)]
        return np.repeat(1 - 2 * ((series + data) % 2), 4)

    a, b = PREFIXES[test]
    q = chips(b, bits[1::2])
    return (chips(a, bits[::2]) + 1j * np.r_[0, 0, q[:-2]]).astype("c8")


@pytest.mark.parametrize(
    ("test", "offset", "rate"), [(False, -1200, 153600), (True, 1200, 192000), (True, 0, 76800)]
)
def test_message_to_private_position(tmp_path, test, offset, rate):
    bits = word()
    assert int("".join(map(str, bits[-48:])), 2) == PARITY
    x = waveform(bits, test)
    x = resample_poly(x, rate, RATE)
    iq = np.pad(x, (round(rate * 0.91), round(rate * 0.3)))
    iq *= np.exp(1j * (2.3 + 2 * np.pi * offset * np.arange(len(iq)) / rate))
    rng = np.random.default_rng(76)
    iq += 0.5 * (rng.normal(size=len(iq)) + 1j * rng.normal(size=len(iq)))
    cut = Cut(
        tmp_path / "missing.sigmf-data",
        datetime(2026, 1, 1, tzinfo=UTC),
        rate,
        HZ,
        rate,
        "ci8",
        128,
        100,
        None,
        (),
    )
    batch = decode_channel(cut, HZ, iq, MODE, work=tmp_path, channel_rate=rate)
    (row,) = batch.positions
    v = row["decoded"]
    assert v["self_test"] is test
    assert v["beacon_id"] == "9934039823D000000000000"
    assert v["country_code"] == 201 and v["certificate"] == 230 and v["serial"] == 573
    assert v["variant"] == "ELT" and v["corrected_bits"] == 0
    assert row["latitude"] == pytest.approx(48.79315354, abs=2e-5)
    assert row["longitude"] == pytest.approx(69.00875866, abs=2e-5)
    assert abs(row["sample_offset"] - 100 - 0.91 * rate) < 4
    with listen_store.run(tmp_path / "test.db", {}) as store:
        for _ in range(2):
            listen_store.save_batch(store, tmp_path, {"path": str(cut.data)}, "one", vars(batch))
        db, _ = store
        assert db.execute("select count(*) from positions").fetchone()[0] == 1
        assert (
            db.execute("select check_kind from messages where passed=1").fetchone()[0]
            == listen_sgb.CHECK
        )


def test_shortened_bch_and_controls():
    bits = word()
    bits[[0, 16, 46, 84, 200, 249]] ^= 1
    delay, check, data = next(packets(waveform(bits), RATE, MODE))
    assert delay == 0 and check == listen_sgb.CHECK
    assert data["corrected_bits"] == 6 and data["bch"] == PARITY
    bits[91] ^= 1
    x = waveform(bits)
    rng = np.random.default_rng(3)
    for control in (
        x,
        x[::-1],
        x[:-1000],
        np.zeros_like(x),
        rng.permutation(x),
        rng.normal(size=x.size) + 1j * rng.normal(size=x.size),
    ):
        assert not list(packets(control, RATE, MODE))


def test_identity_excludes_aircraft_suffix_and_missing_position():
    bits = word()
    bits[43:90] = 1
    bits[90:93] = [1, 0, 0]

    def read():
        updated = word(int("".join(map(str, bits[:202])), 2))
        return next(packets(waveform(updated), RATE, MODE))[2]

    before = read()
    bits[117:137] = 1
    after = read()
    assert before["beacon_id"] == after["beacon_id"]
    assert before["identity_bits"] != after["identity_bits"]
    assert "latitude" not in after and "longitude" not in after
