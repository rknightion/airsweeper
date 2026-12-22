"""A minute of a slow or weak narrow signal is named as well as a few seconds of it."""

import pytest

from airsweeper.model import Certainty
from airsweeper.trial import one


@pytest.mark.parametrize("type_id", ["cw", "ft8"])
def test_slow_signals_in_a_long_recording(type_id: str) -> None:
    named, _ = one(type_id, 20.0, seed=1, seconds=30.0)
    assert named is not None
    assert (named.named.type, named.named.certainty) == (type_id, Certainty.MEASURED)
