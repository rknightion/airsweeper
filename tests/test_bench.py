"""The benchmark writes quality figures only when every detector can take part, as in CI."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from airsweeper import bench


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
