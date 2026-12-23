"""Airspy R2 and Mini, through libairspy.

The library is called directly, not through airspy_rx, because that program ends with success after a short write and
never says that samples were dropped. The library drops them when it is not served for some 50 ms, before any
program sees them, so no buffer of ours can prevent that. It counts them, and the clock is a check on the count.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import CFUNCTYPE, POINTER, byref, c_char_p, c_int, c_uint8, c_uint32, c_uint64, c_void_p
from ctypes.util import find_library
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from airsweeper.sources.base import SETTLE_S, Capture, Pace, RadioInfo, SourceError, Writer

INT16_IQ = 2
OK = 0


class _Transfer(ctypes.Structure):
    _fields_ = (
        ("device", c_void_p),
        ("ctx", c_void_p),
        ("samples", c_void_p),
        ("sample_count", c_int),
        ("dropped_samples", c_uint64),
        ("sample_type", c_int),
    )


_Callback = CFUNCTYPE(c_int, POINTER(_Transfer))


def _library() -> Any:
    name = find_library("airspy")
    if name is None:
        raise SourceError("libairspy is not installed")
    library = ctypes.CDLL(name)
    library.airspy_error_name.restype = c_char_p
    return library


def serials() -> list[str]:
    try:
        library = _library()
    except SourceError, OSError:
        return []
    found = (c_uint64 * 16)()
    count = library.airspy_list_devices(found, 16)
    return [f"{found[i]:016x}" for i in range(max(0, count))]


class Airspy:
    def __init__(self, serial: str = "", library: Any = None) -> None:
        self._library = library or _library()
        self._device = c_void_p()
        if serial:
            number = c_uint64(int(serial, 16))
            result = self._library.airspy_open_sn(byref(self._device), number)
        else:
            result = self._library.airspy_open(byref(self._device))
        if result != OK:
            raise SourceError(f"cannot open the Airspy: {self._say(result)}")
        self._check(self._library.airspy_set_sample_type(self._device, c_int(INT16_IQ)))
        self._check(self._library.airspy_set_rf_bias(self._device, c_uint8(0)))

    def _say(self, code: int) -> str:
        text = self._library.airspy_error_name(c_int(code))
        return text.decode() if text else f"error {code}"

    def _check(self, code: int) -> None:
        if code != OK:
            raise SourceError(f"the Airspy refused a setting: {self._say(code)}")

    def describe(self) -> RadioInfo:
        count = c_uint32()
        self._check(self._library.airspy_get_samplerates(self._device, byref(count), c_uint32(0)))
        rates = (c_uint32 * count.value)()
        self._check(self._library.airspy_get_samplerates(self._device, rates, count))
        best_first = tuple(sorted((int(r) for r in rates), reverse=True))
        gains = tuple(float(g) for g in range(22))
        return RadioInfo("airspy", 24_000_000, 1_766_000_000, best_first, 0.8, gains, "ci16_le")

    def capture(
        self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
    ) -> Capture:
        library, device = self._library, self._device
        if rate_hz < 1_000_000:  # the library would take it for a place in its own list
            raise SourceError("an Airspy needs a rate of at least 1 million samples a second")
        # it need not be one that the radio lists: a Mini lists 6 and 3 million but also gives 10
        self._check(library.airspy_set_samplerate(device, c_uint32(rate_hz)))
        self._check(library.airspy_set_linearity_gain(device, c_uint8(round(gain))))
        wanted = round(seconds * rate_hz)
        skip = round(SETTLE_S * rate_hz)
        left = wanted
        first = 0.0
        pace = Pace(rate_hz, driver_tells=True)
        # opened here, so that a folder that cannot be written to is an error before the radio starts
        with path.open("wb") as out:
            # The callback runs on libairspy's own thread and must return quickly, so another thread writes.
            writer = Writer(out)

            def receive(pointer: Any) -> int:
                nonlocal skip, left, first
                transfer = pointer.contents
                count = transfer.sample_count
                begin = min(skip, count)
                skip -= begin
                if skip:
                    return 0
                if first:
                    pace.lose(transfer.dropped_samples)
                else:
                    first = time.time()
                taken = min(count - begin, left)
                if taken > 0:
                    if writer.full():
                        pace.lose(count - begin)  # all of it: the recording goes on with the next
                    else:
                        writer.put(ctypes.string_at(transfer.samples + 4 * begin, 4 * taken))
                        pace.add(taken)
                        left -= taken
                return 0 if left > 0 else -1

            callback = _Callback(receive)
            began = time.monotonic()
            try:
                self._check(library.airspy_start_rx(device, callback, None))
                self._check(library.airspy_set_freq(device, c_uint32(centre_hz)))
                limit = began + 1.2 * seconds + 5
                while left > 0 and not writer.problem and time.monotonic() < limit:
                    time.sleep(0.02)
                elapsed = time.time() - first if first else 0.0
            finally:
                library.airspy_stop_rx(device)
                writer.close()
        if writer.problem:
            raise writer.problem
        dropped, gaps = pace.finish()
        start = datetime.fromtimestamp(first or time.time(), UTC)
        return Capture(wanted - left, dropped, start, elapsed, gaps)

    def close(self) -> None:
        self._library.airspy_close(self._device)
