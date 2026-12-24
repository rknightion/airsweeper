"""Only private measurements include a synthetic beacon identifier."""

import numpy as np
import pytest

from airsweeper import listen_nav_ident
from airsweeper.synth import aviation


@pytest.mark.parametrize(
    ("make", "variant"), [(aviation.vor, "VOR"), (aviation.ils, "ILS localiser")]
)
def test_repeated_ident(make, variant):
    x = make(np.random.default_rng(5), 20)
    (hit,) = listen_nav_ident.read(x, aviation.NAV_RATE, "nav-ident")
    delay, check, row = hit
    assert 0 < delay < 6 and check is None
    assert row["certainty"] == "measured" and row["variant"] == variant
    assert row["text"] == "TST"
    assert row["parties"] == [{"scheme": "nav-ident", "value": "TST", "role": "sender"}]
    assert row["repeat_offsets_s"][1] == pytest.approx(4.44, abs=0.03)
    assert {"name": "tone", "unit": "Hz", "value": pytest.approx(1020, abs=0.1)} in row[
        "measurements"
    ]


def test_short_ident_and_controls():
    rng = np.random.default_rng(22)
    x = aviation.ils_tones(rng, 20, 0.2, 0.03, 0.1, identifier="ET")

    def read(y):
        return list(listen_nav_ident.read(y, aviation.NAV_RATE, "nav-ident"))

    row = read(x)[0][2]
    assert row["text"] == "ET"
    values = {m["name"]: m["value"] for m in row["measurements"]}
    assert values["depth_90"] == pytest.approx(21.5, abs=0.1)
    assert values["depth_150"] == pytest.approx(18.5, abs=0.1)
    assert values["depth_90_minus_150"] == pytest.approx(3.0, abs=0.1)
    assert not read(x[: aviation.NAV_RATE * 6])
    assert not read(rng.permutation(x))
    assert not read(aviation.ils_tones(rng, 20, 0.2, 0.03, 0))


@pytest.mark.parametrize("make", [aviation.vor, aviation.ils])
def test_busy_bank_context(make):
    rate = aviation.NAV_RATE
    iq = make(np.random.default_rng(5), 20)
    history = listen_nav_ident.History()

    def window(start, stop):
        return list(
            listen_nav_ident.read(
                iq[round(start * rate) : stop * rate],
                rate,
                "nav-ident",
                history=history,
                origin=start,
            )
        )

    assert not window(0, 4)
    assert not window(3.5, 8)
    result = window(7.5, 12) + window(11.5, 16)
    assert result and all(0 <= delay < 4.5 and row["text"] == "TST" for delay, _, row in result)
    assert not window(11.5, 16)
    assert not window(17, 20)
    assert len(history.iq) == 3 * rate
