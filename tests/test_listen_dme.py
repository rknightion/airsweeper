"""Generated DME measurements and their private observation rows."""

import json

import numpy as np
import pytest

from airsweeper import listen_dme, listen_store
from airsweeper.synth.aviation import DME_RATE, dme


@pytest.mark.parametrize(("seed", "variant", "spacing"), [(2, "X", 12), (4, "Y", 30)])
def test_pairs(tmp_path, seed, variant, spacing):
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(DME_RATE // 2, dtype="f4").view("c8")
    iq = np.concatenate([noise, dme(rng=np.random.default_rng(seed), seconds=0.25) + 0.02 * noise])
    (hit,) = listen_dme.read(iq, DME_RATE, "dme")
    delay, check, data = hit
    assert delay == 0.25 and check is None
    assert data["certainty"] == "measured" and data["variant"] == variant
    assert "frame_hex" not in data and "passed" not in data
    row = dict(data, sample_offset=round(delay * DME_RATE), frequency_hz=1003000000, mode="dme")
    with listen_store.run(tmp_path / "measure.db", {}) as (db, run):
        for _ in range(2):
            listen_store.insert(
                db,
                run,
                tmp_path,
                [("observations", row)],
                {"path": "generated", "start": "2026-01-01T00:00:00Z"},
            )
        (saved,) = db.execute("SELECT sample_offset,fields FROM observations")
        assert saved[0] == DME_RATE // 4
        values = {m["name"]: (m["value"], m["unit"]) for m in json.loads(saved[1])["measurements"]}
        assert values["spacing"] == (pytest.approx(spacing, abs=0.2), "us")
        assert 2100 < values["pair_rate"][0] < 3300
        assert not db.execute("SELECT 1 FROM messages").fetchall()


def test_narrow_channel_rejected():
    with pytest.raises(ValueError, match="DME"):
        list(listen_dme.read(np.zeros(48000, "c8"), 48000, "dme"))
