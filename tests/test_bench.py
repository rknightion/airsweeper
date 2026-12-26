"""How the benchmark gates its reported results and writes quality figures."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path

import pytest

from airsweeper import bench
from airsweeper.taxonomy import Quality, SignalType, Taxonomy


def _all_right(tasks: Sequence[bench.Task], jobs: int) -> list[bench.Result]:
    return [bench.Result(t, found=True, level=2, seconds=1.0) for t in tasks]


def test_quality_is_not_written_while_a_program_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(bench, "QUALITY", tmp_path)
    monkeypatch.setattr(bench, "missing_programs", lambda detector: detector.needs)
    monkeypatch.setattr(bench, "execute", _all_right)
    # also for a family that needs no program itself: a missing detector gives none of its wrong names
    assert bench.run("full", families=["srd"], types=["sigfox"], update=True) == 2
    assert "rtl_433" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_quality_is_written_when_nothing_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench, "QUALITY", tmp_path)
    monkeypatch.setattr(bench, "missing_programs", lambda detector: [])
    monkeypatch.setattr(bench, "execute", _all_right)
    assert bench.run("full", types=["sigfox"], update=True) == 0
    assert "floor = 0.9" in (tmp_path / "srd.toml").read_text("utf-8")


def _set_floors(monkeypatch: pytest.MonkeyPatch, floors: dict[str, float]) -> None:
    known = Taxonomy(
        {name: SignalType(name, name, "synthetic", "signal", "") for name in floors},
        {name: Quality(floor=floor) for name, floor in floors.items()},
    )
    monkeypatch.setattr(bench, "load", lambda: known)


@pytest.mark.parametrize(
    ("name", "floor", "right_by_level", "fails"),
    [
        ("sensor-alarm", 0.73, (2, 3), False),
        ("sigfox", 0.9, (2, 2), True),
        ("sigfox", 0.9, (2, 3), False),
    ],
    ids=["alarm-5-of-8", "high-floor-4-of-8", "high-floor-5-of-8"],
)
def test_ci_floor_binomial(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    floor: float,
    right_by_level: tuple[int, int],
    fails: bool,
) -> None:
    _set_floors(monkeypatch, {name: floor})
    results = [
        bench.Result(bench.Task("type", name, level, seed), found=True, level=2 * (seed < right))
        for level, right in zip((10.0, 20.0), right_by_level, strict=True)
        for seed in range(4)
    ]
    problems = bench.judge(bench.summarise(results))
    assert bool(problems) == fails, problems


def test_ci_floor_rejects_total_loss_with_four_requested_trials(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_floors(monkeypatch, {"sensor-meter": 0.32, "sensor-other": 0.4, "sigfox": 0.9})
    monkeypatch.setattr(bench, "missing_programs", lambda detector: [])
    counts: Counter[tuple[str, float]] = Counter()

    def all_missed(tasks: Sequence[bench.Task], jobs: int) -> list[bench.Result]:
        # Each seed must give a separate trial, not another count of the same scene.
        counts.update((t.name, t.snr_db) for t in set(tasks) if t.kind == "type")
        return [bench.Result(t, found=True, seconds=1.0) for t in tasks]

    monkeypatch.setattr(bench, "execute", all_missed)
    assert bench.run("ci", types=["sensor-meter", "sensor-other", "sigfox"], trials=4) == 1
    assert counts == {
        (name, level): count
        for name, count in (("sensor-meter", 8), ("sensor-other", 8), ("sigfox", 4))
        for level in (10.0, 20.0)
    }
    assert {line.split(":", 1)[0] for line in capsys.readouterr().err.splitlines()} == {
        "FAIL sensor-meter",
        "FAIL sensor-other",
        "FAIL sigfox",
    }
