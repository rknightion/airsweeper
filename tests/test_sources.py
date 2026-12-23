"""The radio drivers, against stand-ins for the driver library and the outside program."""

from __future__ import annotations

import ctypes
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from airsweeper.sources.airspy import Airspy, _Transfer
from airsweeper.sources.base import SETTLE_S, SourceError
from airsweeper.sources.rtlsdr import RtlSdr, serials

RATE = 1_000_000
BLOCK = 65_536


class Library:
    """Sends a rising count as samples, so that a missing or repeated one shows."""

    def __init__(self, refuse: str = "", drop: int = 0) -> None:
        self.refuse = refuse
        self.drop = drop
        self.calls: list[tuple[str, int]] = []
        self.running = threading.Event()
        self.thread: threading.Thread | None = None

    def airspy_error_name(self, code: Any) -> bytes:
        return b"AIRSPY_ERROR_MADE_UP"

    def airspy_get_samplerates(self, device: Any, out: Any, count: Any) -> int:
        if count.value == 0:
            out._obj.value = 2
        else:
            out[0], out[1] = 2_500_000, 10_000_000
        return 0

    def airspy_start_rx(self, device: Any, callback: Any, context: Any) -> int:
        self.running.set()

        def send() -> None:
            sent = 0
            while self.running.is_set():
                numbers = np.arange(sent, sent + BLOCK, dtype=np.uint32)
                sent += BLOCK
                transfer = _Transfer(
                    None, None, numbers.ctypes.data, BLOCK, self.drop if sent == 4 * BLOCK else 0, 2
                )
                if callback(ctypes.pointer(transfer)) != 0:
                    return

        self.thread = threading.Thread(target=send)
        self.thread.start()
        return 0

    def airspy_stop_rx(self, device: Any) -> int:
        self.running.clear()
        assert self.thread
        self.thread.join()
        return 0

    def __getattr__(self, name: str) -> Any:
        def call(device: Any, value: Any = None) -> int:
            self.calls.append((name, getattr(value, "value", 0)))
            return -1 if name == self.refuse else 0

        return call


def test_airspy_keeps_every_sample_after_settling(tmp_path: Path) -> None:
    library = Library()
    radio = Airspy(library=library)
    captured = radio.capture(100_000_000, RATE, 0.5, 14.0, tmp_path / "iq")
    numbers = np.fromfile(tmp_path / "iq", np.uint32)
    first = round(SETTLE_S * RATE)
    assert captured.samples == numbers.size == RATE // 2
    assert np.array_equal(numbers, np.arange(first, first + RATE // 2))
    assert captured.dropped == 0
    assert ("airspy_set_freq", 100_000_000) in library.calls
    assert ("airspy_set_linearity_gain", 14) in library.calls
    assert ("airspy_set_rf_bias", 0) in library.calls  # power on the aerial socket stays off


def test_airspy_reports_what_the_driver_dropped(tmp_path: Path) -> None:
    captured = Airspy(library=Library(drop=1234)).capture(
        100_000_000, RATE, 0.5, 14.0, tmp_path / "iq"
    )
    assert captured.dropped == 1234


def test_airspy_offers_its_best_rate_first() -> None:
    assert Airspy(library=Library()).describe().rates == (10_000_000, 2_500_000)


def test_airspy_never_starts_without_a_file_to_write(tmp_path: Path) -> None:
    library = Library()
    with pytest.raises(FileNotFoundError):
        Airspy(library=library).capture(100_000_000, RATE, 0.1, 14.0, tmp_path / "gone" / "iq")
    assert library.thread is None


def test_airspy_that_refuses_is_an_error(tmp_path: Path) -> None:
    radio = Airspy(library=Library(refuse="airspy_set_samplerate"))
    with pytest.raises(SourceError, match="AIRSPY_ERROR_MADE_UP"):
        radio.capture(100_000_000, RATE, 0.1, 14.0, tmp_path / "iq")
    with pytest.raises(SourceError, match="cannot open"):
        Airspy(library=Library(refuse="airspy_open"))


PROGRAM = """#!/usr/bin/env python3
import sys, time
arguments = sys.argv[1:]
if "99" in arguments:
    sys.stderr.write("Found 2 device(s):\\n  0:  Realtek, RTL2838UHIDIR, SN: 00000001\\n")
    sys.stderr.write("  1:  Realtek, RTL2838UHIDIR, SN: made-up-2\\n\\nNo supported devices.\\n")
    sys.exit(1)
open(WHERE, "w").write(" ".join(arguments))
if STUCK:
    time.sleep(30)
count = 2 * int(arguments[arguments.index("-n") + 1])
sys.stdout.buffer.write((bytes(range(250)) * (count // 250 + 1))[: count if GOOD else 0])
"""


def _program(
    folder: Path, monkeypatch: pytest.MonkeyPatch, good: bool = True, stuck: bool = False
) -> Path:
    path = folder / "rtl_sdr"
    text = (
        PROGRAM.replace("WHERE", repr(str(folder / "arguments")))
        .replace("GOOD", str(good))
        .replace("STUCK", str(stuck))
    )
    path.write_text(text)
    path.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder), prepend=":")
    return folder / "arguments"


def test_rtlsdr_lists_radios(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _program(tmp_path, monkeypatch)
    assert serials() == ["00000001", "made-up-2"]


def test_rtlsdr_keeps_every_sample_after_settling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arguments = _program(tmp_path, monkeypatch)
    captured = RtlSdr("made-up-2").capture(433_000_000, 2_048_000, 0.2, 28.0, tmp_path / "iq")
    data = np.fromfile(tmp_path / "iq", np.uint8)
    first = 2 * round(SETTLE_S * 2_048_000)
    assert captured.samples == data.size // 2 == round(0.2 * 2_048_000)
    assert np.array_equal(data, (np.arange(first, first + data.size) % 250).astype(np.uint8))
    assert "-f 433000000 -s 2048000 -g 28.0" in arguments.read_text()
    assert "-d made-up-2" in arguments.read_text()


def test_rtlsdr_that_hangs_is_given_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _program(tmp_path, monkeypatch, stuck=True)
    monkeypatch.setattr("airsweeper.sources.rtlsdr.PATIENCE_S", 0.5)
    began = time.monotonic()
    with pytest.raises(SourceError, match="no samples"):
        RtlSdr().capture(433_000_000, 2_048_000, 0.1, 28.0, tmp_path / "iq")
    assert time.monotonic() - began < 10


def test_rtlsdr_with_no_samples_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _program(tmp_path, monkeypatch, good=False)
    with pytest.raises(SourceError, match="no samples"):
        RtlSdr().capture(433_000_000, 2_048_000, 0.1, 28.0, tmp_path / "iq")
