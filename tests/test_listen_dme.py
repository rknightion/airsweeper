"""Generated DME measurements and their private observation rows."""

import json

import numpy as np
import pytest

from airsweeper import listen_dme, listen_store
from airsweeper.synth.aviation import DME_RATE, dme, keyed_pairs, keyed_reply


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


@pytest.mark.parametrize(
    "period,cadence,gap",
    [(40, 1350, False), (42, 1350, False), (40, 1150, False), (40, 1350, True)],
)
def test_ident_history(period, cadence, gap):
    history = listen_dme.History()
    hits = []
    for tick in range(0, 4700, 25):
        if gap and tick == 1000:
            continue
        pulses = keyed_pairs(tick / 100, period, cadence)
        result = history.identify(tick, pulses)
        if result:
            hits.append(result)
        assert history.identify(tick, pulses) is None
    if period == 40 and cadence == 1350 and not gap:
        assert len(hits) == 1
        assert hits[0][:2] == ("ET", pytest.approx(40))
    else:
        assert not hits


def test_keyed_reply_iq(tmp_path):
    rate = 2_000_000
    history = listen_dme.History()
    rng = np.random.default_rng(45)
    rows = []
    for tick in range(0, 800, 25):
        iq = keyed_reply(rng, rate, tick / 100, period=5)
        for delay, check, row in listen_dme.read(
            iq, rate, "dme", history=history, origin=tick / 100
        ):
            if "text" in row:
                assert check is None and 0 <= delay < 0.25
                rows.append(row)
    assert len(rows) == 1
    assert rows[0]["parties"] == [{"scheme": "nav-ident", "role": "sender", "value": "ET"}]
    assert rows[0]["certainty"] == "measured"
    row = dict(rows[0], sample_offset=0, frequency_hz=1003000000, mode="dme")
    with listen_store.run(tmp_path / "ident.db", {}) as (db, run):
        listen_store.insert(
            db,
            run,
            tmp_path,
            [("observations", row)],
            {"path": "generated", "start": "2026-01-01T00:00:00Z"},
        )
        (saved,) = db.execute("SELECT json_extract(fields, '$.text') FROM observations")
        assert saved[0] == "ET"
        assert not db.execute("SELECT 1 FROM messages").fetchall()
