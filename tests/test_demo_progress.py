"""Progress through the synthetic demo command."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

from airsweeper import demo
from airsweeper.cli import main


class _Output(io.StringIO):
    """Observe which lines become visible together on buffered stdout."""

    def __init__(self) -> None:
        super().__init__()
        self.flushed: list[str] = []
        self.offset = 0

    def flush(self) -> None:
        self.flushed.append(self.getvalue()[self.offset :])
        self.offset = self.tell()
        super().flush()


def test_demo_flushes_each_completion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Two short slices keep the real recorder and analyser path cheap.
    monkeypatch.setattr(demo, "demo_ranges", lambda: ((40.0, 41.0), (45.0, 46.0)))
    stdout = _Output()
    monkeypatch.setattr(sys, "stdout", stdout)

    argv = ["demo", "--data", str(tmp_path), "--no-web", "--seconds", "1"]
    # Each invocation records another pass, even when the folder already has results.
    for _ in range(2):
        stdout.flushed.clear()
        assert main(argv) == 0
        progress = [
            chunk for chunk in stdout.flushed if chunk.startswith(("recorded ", "analysed "))
        ]
        assert progress == [
            "recorded 1 of 2\n",
            "recorded 2 of 2\n",
            "analysed 1 of 2\n",
            "analysed 2 of 2\n",
        ], "each demo completion must be flushed separately"
