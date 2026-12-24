"""Generated short transmissions on either side of a streaming boundary."""

import numpy as np
import pytest

from airsweeper.burst_scan import scan
from airsweeper.synth.base import fm


def test_short_bursts_in_noise_across_blocks():
    rng = np.random.default_rng(319)
    rate = 512000
    iq = (rng.standard_normal(rate * 3, dtype="f4") * 0.25).view("c8")
    assert list(scan([iq], rate)) == []
    starts = [0, rate * 1055 // 1000, len(iq) - rate // 500]
    for start in starts:
        f = rng.choice([-20000.0, 20000.0], size=64).repeat(16)
        iq[start : start + len(f)] += fm(f + 103000, rate)
    marks = list(scan(np.array_split(iq, 29), rate))
    assert marks == list(scan([iq], rate))
    for start in starts:
        assert any(
            m.start < start + 1024 and m.stop > start and m.low_hz < 124000 and m.high_hz > 82000
            for m in marks
        )
    assert all(0 <= m.start < m.stop <= len(iq) for m in marks)


def test_no_phantom_burst_in_partial_final_row():
    assert not list(scan([np.ones(16001, dtype="c8")], 160000))
    assert not list(scan([np.zeros(16001, dtype="c8")], 160000))
    with pytest.raises(ValueError):
        list(scan([np.zeros(100, dtype="c8")], 160000))
    with pytest.raises(ValueError):
        list(scan([np.zeros(10000, dtype="c8")], 44100))


def test_burst_confined_to_partial_row_uses_last_full_millisecond():
    rate = 160000
    noise = np.random.default_rng(31).standard_normal(2 * 16080, dtype="f4").view("c8")
    before = list(scan([noise[:16000]], rate))
    noise[16000:] += 8 * fm(np.full(80, 19000.0), rate)
    marks = list(scan([noise[:16000], noise[16000:]], rate))
    assert [m for m in marks if m.stop <= 16000] == before
    assert any(m.start == 15920 and m.stop == 16080 and m.low_hz < 19000 < m.high_hz for m in marks)


def _collect(path, meta, batch, eof):
    import json

    with (path.parent / "results").open("a") as output:
        print(json.dumps([batch.tolist(), eof]), file=output)


def test_spawned_harvest_observes_each_original_sample_once(tmp_path):
    import json
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    from airsweeper.harvest import decode, parse
    from airsweeper.harvest.bursts import BurstPass
    from airsweeper.sigmf import Reader
    from airsweeper.synth.scene import write_scene

    rng = np.random.default_rng(257)
    rate = 200000
    iq = rng.standard_normal(2 * rate * 2 + 130, dtype="f4").view("c8") * 0.01
    iq[210900:211300] += fm(np.full(400, 31000.0), rate)
    meta = write_scene(tmp_path, "generated", iq, 200000000, rate)
    path = tmp_path / "generated.sigmf-meta"
    requests = parse(["200031000:15000:observe", "199980000:15000:observe"])
    work = decode.Work(path, meta, requests, 0, False, tmp_path, True, observer=BurstPass(_collect))
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
        rows, errors, _, _ = pool.submit(decode.scan, work, None).result(timeout=60)
    assert not errors
    assert rows
    results = [json.loads(line) for line in (tmp_path / "results").read_text().splitlines()]
    assert [n for _, n in results if n is not None] == [len(iq)]
    observed = [q for batch, _ in results for q in batch]
    with Reader(tmp_path, meta) as reader:
        expected = list(scan([reader.read(0, meta.samples)], rate))
    assert expected
    np.testing.assert_allclose(
        observed, [[q.start, q.stop, q.low_hz, q.high_hz, q.excess_db] for q in expected]
    )


def test_failed_stream_never_publishes_a_complete_scan(tmp_path):
    from airsweeper.harvest.bursts import BurstPass
    from airsweeper.sigmf import Meta, RecordingError

    results = []
    observer = BurstPass(lambda path, meta, batch, n: results.append(n))
    meta = Meta("test", "ci16_le", 200000, 400000, 20000000, "2025-01-01T00:00:00Z", "input")
    with pytest.raises(RecordingError), observer(tmp_path, meta) as take:
        take(np.zeros(300000, dtype="c8"))
    assert results == [None]


def test_saved_window_never_opens_a_raw_observer(tmp_path):
    from airsweeper.harvest.decode import Work, source
    from airsweeper.sigmf import Meta

    def forbidden(*args):
        raise AssertionError("replay has no original stream")

    meta = Meta("test", "ci16_le", 200000, 400000, 10000, "2025-01-01T00:00:00Z", "input")
    saved = ({"hz": 420000, "width": 15000},)
    work = Work(tmp_path, meta, (), 0, False, tmp_path, True, saved, observer=forbidden)
    assert not list(source(work, set(), None, None))
