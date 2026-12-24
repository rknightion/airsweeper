"""Synthetic scan and slice geometry."""

import math

import pytest

from airsweeper.slicing import Band, Slice, continuous, required_band, slice_centre


def test_occupied_width_and_decoder_window_both_need_margin():
    flat = Slice(Band(-20000, 20000), 250, 401)
    for widths in ([5000, 50000], [50000, 5000]):
        needed = required_band(0, widths)
        assert needed == Band(-32500, 32500)
        assert not flat.covers(needed, 100001)
    assert flat.covers(required_band(0, [0]), 100001)
    assert not flat.covers(required_band(0, [0]), 100251)


def test_drift_and_grid_rounding():
    assert required_band(1e9, [100]) == Band(999988750, 1000011250)
    wanted = Band(-9996, 10004)
    assert slice_centre(wanted, 20000, 10) is None
    assert slice_centre(wanted, 20010, 10) == 0
    assert wanted.intersect(Band(-5000, 15000)) == Band(-5000, 10004)


@pytest.mark.parametrize("width", [math.nan, math.inf, -1])
def test_bad_estimate_cannot_hide_behind_a_good_one(width):
    with pytest.raises(ValueError):
        required_band(1e8, [25000, width])


def test_continuous_scan():
    assert continuous([(4, 10), (0, 5)], 10)
    assert not continuous([(0, 5), (2, 5), (6, 10)], 10)
    assert not continuous([(0, 9)], 10)
    assert not continuous([], 0)
