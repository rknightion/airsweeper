"""What happens to a recording when a detector goes wrong, and what counts as part of another signal."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Literal

import pytest

from airsweeper import examine
from airsweeper.detectors.base import Context, SliceSubject, ToolError, run_tool
from airsweeper.model import Candidate, Certainty, Evidence, Fact
from airsweeper.synth.scene import Placement
from tests.helpers import CENTRE, record, tone


class Slice:
    name = "fake"
    version = 1
    scope: Literal["slice"] = "slice"
    types = ("am-voice",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {}

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def wants(self, candidate: Candidate) -> bool:
        return True

    def examine(self, subject: SliceSubject, context: Context) -> Iterable[Evidence]:
        if self.error:
            raise self.error
        main = max(subject.candidates, key=lambda c: c.snr_db)
        covers = (main.centre_hz - 50_000, main.centre_hz + 50_000)
        yield Evidence("am-voice", Certainty.MEASURED, 1.0, {}, main, covers=covers)


def _run(folder: Path, monkeypatch: pytest.MonkeyPatch, detector: Slice) -> examine.Analysis:
    low, high = Placement(tone(), CENTRE + 100_000, 30), Placement(tone(), CENTRE + 130_000, 20)
    _, reader = record(folder, [low, high])
    monkeypatch.setattr(examine, "detectors", lambda: (detector,))
    with reader:
        return examine.Examiner(reader).run()


def test_a_crash_is_reported_without_its_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    analysis = _run(tmp_path, monkeypatch, Slice(ValueError("a decoded message")))
    assert analysis.errors == ("fake: ValueError",)
    assert len(analysis.observations) == 2


def test_a_program_is_told_only_the_name_of_its_input() -> None:
    # rtl_433 takes "250k" or "am" anywhere in the path for a setting, and a random folder has those now and then
    assert (
        run_tool(["echo", "{input}"], b"", "_433.920M_250k.cs16", 5)
        == b"input_433.920M_250k.cs16\n"
    )


def test_a_failed_program_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    analysis = _run(tmp_path, monkeypatch, Slice(ToolError("rtl_433", "exit 1")))
    assert analysis.errors == ("fake: rtl_433: exit 1",)


def test_parts_of_a_named_signal_are_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    analysis = _run(tmp_path, monkeypatch, Slice())
    assert [(o.named.type, o.inside) for o in analysis.observations] == [
        ("am-voice", False),
        (None, True),
    ]
    assert analysis.errors == ()
