"""The radio drivers, against stand-ins for the driver library and the outside program."""

from __future__ import annotations

import ctypes
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from airsweeper.sources.airspy import Airspy, _Transfer
from airsweeper.sources.base import SETTLE_S, Pace, SourceError, Writer
from airsweeper.sources.rtlsdr import RtlSdr, serials

RATE = 1_000_000
BLOCK = 65_536


def _paced(
    seconds: float, late: Callable[[float], float] = lambda t: 0.0, rate: float = RATE
) -> Pace:
    """What the clock makes of blocks of 20 ms that arrive late(t) seconds after they were sampled."""
    pace = Pace(RATE)
    for n in range(1, round(seconds * 50) + 1):
        pace.add(round(rate / 50), at=n / 50 + late(n / 50))
    return pace


def test_clock_finds_each_gap_and_its_place() -> None:
    lost, gaps = _paced(10, lambda t: 0.25 * (t > 3) + 0.1 * (t > 7)).finish()
    assert lost == pytest.approx(0.35 * RATE, abs=10)
    assert [at for at, _ in gaps] == [3 * RATE, 7 * RATE]
    assert [count for _, count in gaps] == pytest.approx([0.25 * RATE, 0.1 * RATE], abs=10)


@pytest.mark.parametrize(
    "late",
    [
        lambda t: 0.8 * (3 < t < 4),  # a stall, after which everything still comes
        lambda t: 0.015 * (round(50 * t) % 7) / 7,  # blocks that are never quite on time
        lambda t: 1e-4 * t,  # a radio whose clock is out by 100 parts in a million
        lambda t: 0.95 * (t > 9.9),  # the last samples are handed over late
    ],
    ids=["stall", "jitter", "crystal", "end"],
)
def test_clock_does_not_take_a_delay_for_loss(late: Callable[[float], float]) -> None:
    assert _paced(10, late).finish() == (0, ())


def test_clock_counts_many_gaps_that_are_each_too_short_to_place() -> None:
    lost, gaps = _paced(10, lambda t: 0.01 * int(4 * t)).finish()
    assert lost == pytest.approx(0.36 * RATE, rel=0.05)
    assert gaps == ()


def test_clock_adds_what_the_driver_reports_only_once() -> None:
    pace = Pace(RATE, driver_tells=True)
    for n in range(1, 501):
        if n == 200:
            pace.lose(RATE // 10)
        pace.add(RATE // 50, at=n / 50 + 0.1 * (n >= 200))
    assert pace.finish() == (RATE // 10, ((199 * RATE // 50, RATE // 10),))


def test_a_short_capture_is_not_called_whole() -> None:
    assert _paced(1.5).finish() == (None, ())


def test_a_radio_that_is_too_fast_is_found_in_a_short_recording() -> None:
    pace = Pace(6 * RATE)
    for n in range(1, 151):  # asked for 5 seconds at 6 million, and got them in 3 at 10 million
        pace.add(RATE // 5, at=n / 50)
    with pytest.raises(SourceError, match=r"gives 10\.\d+ million samples a second, not 6\.00"):
        pace.finish()


@pytest.mark.parametrize("share", [0.6, 1.7])
def test_another_rate_than_asked_for_is_an_error(share: float) -> None:
    with pytest.raises(SourceError, match=f"gives {share:.2f} million samples a second, not 1.00"):
        _paced(10, rate=share * RATE).finish()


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
    assert captured.gaps == ((3 * BLOCK - round(SETTLE_S * RATE), 1234),)


def test_airspy_counts_a_whole_block_that_finds_no_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Full(Writer):
        """Has no room once, for the block of which only a part is still wanted."""

        refused = False

        def full(self) -> bool:
            refuse = not self.refused and RATE // 2 - self._given // 4 < BLOCK
            self.refused = self.refused or refuse
            return refuse

    monkeypatch.setattr("airsweeper.sources.airspy.Writer", Full)
    captured = Airspy(library=Library()).capture(100_000_000, RATE, 0.5, 14.0, tmp_path / "iq")
    numbers = np.fromfile(tmp_path / "iq", np.uint32)
    assert captured.dropped == numbers[-1] - numbers[0] + 1 - numbers.size == BLOCK
    assert captured.gaps[0][1] == BLOCK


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


RADIO = """#!/usr/bin/env python3
# A radio that samples by the clock and holds QUEUE_S of samples. When it cannot hand them over it loses the rest.
# Each sample holds its own number, in steps of 50.
import array, sys, time
arguments = sys.argv[1:]
rate = int(arguments[arguments.index("-s") + 1])
count = int(arguments[arguments.index("-n") + 1])
sent = at = 0
began = time.monotonic()
pauses = PAUSES
while sent < count:
    if pauses and sent >= pauses[0][0] * rate:
        time.sleep(pauses.pop(0)[1])
    made = int((time.monotonic() - began) * rate)
    at = max(at, made - int(QUEUE_S * rate))
    size = min(rate // 50, count - sent)
    if made - at < size:
        time.sleep(0.005)
        continue
    numbers = array.array("H", ((n // 50) % 65536 for n in range(at, at + size)))
    sys.stdout.buffer.write(numbers.tobytes())
    sys.stdout.buffer.flush()
    at += size
    sent += size
"""
SLOW = 250_000


def _radio(
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    queue_s: float,
    pauses: list[tuple[float, float]],
) -> None:
    path = folder / "rtl_sdr"
    path.write_text(RADIO.replace("QUEUE_S", str(queue_s)).replace("PAUSES", str(pauses)))
    path.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder), prepend=":")


def _jumps(data: bytes) -> list[tuple[int, int]]:
    """Where samples are missing from a file, and how many, both to within 50."""
    steps = np.diff(np.frombuffer(data, "<u2").astype(np.int32)) % 65_536
    return [(int(at) + 1, 50 * int(steps[at] - 1)) for at in np.flatnonzero(steps > 1)]


def test_rtlsdr_reports_samples_that_never_came(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _radio(tmp_path, monkeypatch, queue_s=0.1, pauses=[(1.0, 0.5)])
    captured = RtlSdr().capture(433_000_000, SLOW, 3.0, 28.0, tmp_path / "iq")
    lost = sum(count for _, count in _jumps((tmp_path / "iq").read_bytes()))
    assert captured.samples == 3 * SLOW  # the file looks whole
    assert lost > 0.3 * SLOW
    assert captured.dropped is not None
    assert abs(captured.dropped - lost) < 0.05 * SLOW
    ((place, _),) = _jumps((tmp_path / "iq").read_bytes())
    assert any(abs(at - place) < 0.15 * SLOW for at, _ in captured.gaps)


@pytest.mark.parametrize(
    "pauses", [[(1.0, 0.5)], [(2.7, 0.9)]], ids=["in the middle", "before the last samples"]
)
def test_rtlsdr_samples_that_come_late_are_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pauses: list[tuple[float, float]]
) -> None:
    _radio(tmp_path, monkeypatch, queue_s=60.0, pauses=pauses)
    captured = RtlSdr().capture(433_000_000, SLOW, 3.0, 28.0, tmp_path / "iq")
    assert not _jumps((tmp_path / "iq").read_bytes())
    assert captured.dropped == 0


def test_rtlsdr_loses_nothing_while_the_disk_stalls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _radio(tmp_path, monkeypatch, queue_s=0.5, pauses=[])
    os.mkfifo(tmp_path / "iq")
    kept = bytearray()

    def disk() -> None:
        with (tmp_path / "iq").open("rb") as pipe:
            kept.extend(pipe.read(SLOW))
            time.sleep(1.5)
            kept.extend(pipe.read())

    reader = threading.Thread(target=disk)
    reader.start()
    captured = RtlSdr().capture(433_000_000, SLOW, 3.0, 28.0, tmp_path / "iq")
    reader.join()
    assert len(kept) == 2 * 3 * SLOW
    assert not _jumps(bytes(kept))
    assert captured.dropped == 0
