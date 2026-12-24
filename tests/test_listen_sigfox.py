"""Generated DBPSK across a channel bank. The message stays private."""

import numpy as np
import pytest
from scipy import signal

from airsweeper import listen_devices, listen_sigfox
from airsweeper.synth import srd


@pytest.mark.parametrize("kind", range(5))
def test_sigfox(kind):
    rng = np.random.default_rng(31)
    wave = srd.sigfox_wave(rng, 9, 100, (kind,))
    rows = list(listen_devices.packets(wave, 4000, "sigfox"))
    assert [r[2]["copy"] for r in rows[:3]] == [1, 2, 3]
    assert len({r[2]["header_hex"] for r in rows[:3]}) == 1
    assert rows[0][0] == pytest.approx(0.05, abs=0.025)
    assert all(
        r[1] == "Sigfox CRC-16" and "body_hex" not in r[2] and not r[2]["mac_checked"] for r in rows
    )


def test_bank_and_controls():
    rng = np.random.default_rng(42)
    iq = srd.sigfox_wave(rng, 3, 100, (4,))
    x = signal.resample_poly(iq, 125, 2)
    t = np.arange(len(x)) / 250000
    noise = 0.1 * (rng.normal(size=len(x)) + 1j * rng.normal(size=len(x)))

    def receive(y):
        return list(listen_devices.packets(y, 250000, "sigfox"))

    [one, two] = sorted(
        receive(
            noise + x * np.exp(2j * np.pi * 62012 * t) + 0.6 * x * np.exp(-2j * np.pi * 34373 * t)
        ),
        key=lambda r: r[2]["offset_hz"],
    )
    assert one[2]["offset_hz"] == pytest.approx(-34373, abs=5)
    assert two[2]["offset_hz"] == pytest.approx(62012, abs=5)
    assert not receive(noise)
    assert not receive(x * np.exp(2j * np.pi * 110000 * t) + noise)
    x[int(0.9 * 250000) :] *= -1
    assert not receive(x + noise)


def test_hopping_copies_across_window():
    # Class E takes 209 symbols with the initial reference and has a 0.5 s gap.
    rng = np.random.default_rng(987)
    wave = srd.sigfox_wave(rng, 7.8, 100, (4,))
    carriers = [-703, 58, 1111]
    t = np.arange(len(wave)) / 4000
    hz = np.repeat(carriers, 10360)
    x = wave * np.exp(2j * np.pi * t * np.pad(hz, (0, len(t) - len(hz))))
    rows = list(listen_devices.packets(np.pad(x, (7 * 4000, 0)), 4000, "sigfox"))
    assert [r[2]["copy"] for r in rows] == [1, 2, 3]
    assert [r[2]["offset_hz"] for r in rows] == pytest.approx(carriers, abs=5)
    assert len({r[2]["sequence"] for r in rows}) == 1


def test_steady_carrier_does_not_exhaust_search():
    rate = 250000
    wave = srd.sigfox_wave(np.random.default_rng(71), 3, 100, (4,))
    burst = signal.resample_poly(wave, 125, 2)
    t = np.arange(8 * rate) / rate
    iq = 0.75 * np.exp(-2j * np.pi * 62500 * t)
    iq[-len(burst) :] += 0.15 * burst * np.exp(2j * np.pi * 32000 * t[: len(burst)])
    [row] = list(listen_devices.packets(iq, rate, "sigfox"))
    assert row[2]["offset_hz"] == pytest.approx(32000, abs=5)
    assert not row[2]["candidate_limit_reached"]


def test_limit_is_visible_even_without_a_frame(monkeypatch):
    monkeypatch.setattr(listen_sigfox, "_LIMIT", 1)
    stats = {}
    iq = np.tile(np.array([1, 1j, 1, -1j], dtype="c8"), 8000)
    with pytest.warns(RuntimeWarning, match="candidate limit reached"):
        assert not list(listen_sigfox.read(iq, 4000, "sigfox", stats=stats))
    assert stats["raw_candidates"] > 128
    assert stats["limit_reached"]
