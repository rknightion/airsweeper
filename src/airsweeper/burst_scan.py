"""Blind short-burst search on one-millisecond spectra.

Pass consecutive blocks to scan(). Each cell is divided by its own time
average before looking for excess power. This deliberately loses continuous
signals, which need the ordinary survey. No band plan or decoder is involved.
"""

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

# (duration in ms, width in groups of eight FFT bins). Include a two-ms
# window at every ms, and offset the wider frequency grids by half a box.
_BOXES = ((1, 1), (2, 4), (2, 8), (2, 16), (4, 8), (8, 16), (16, 1), (32, 4), (32, 16), (32, 32))
_GROUP = 8
_CONTEXT = 32
_BLOCK = 1024


@dataclass(frozen=True, slots=True)
class Burst:
    start: int
    stop: int
    low_hz: float
    high_hz: float
    excess_db: float


def _search(iq: Any, bins: int, xp: Any) -> NDArray[np.float64]:
    """Run on NumPy or CuPy. Transfer only indices of selected boxes and their levels."""
    rows, tail = divmod(iq.size, bins)
    spectra = xp.fft.fft(iq[: rows * bins].reshape(rows, bins), axis=1)
    power = xp.abs(spectra) ** 2
    floor = power.mean(axis=0)
    if tail:
        # Padding a carrier with silence spreads its energy across quiet bins.
        # Cover the tail with a full FFT ending at EOF. It overlaps the last
        # regular row so keep it out of the reference and multi-row sums.
        last = xp.abs(xp.fft.fft(iq[-bins:])) ** 2
        power = xp.concatenate((power, last[None, :]))
    # Equalise each bin separately so that a steady carrier cannot dominate a box.
    scaled = power / xp.maximum(floor, 1e-20)
    cells = xp.fft.fftshift(scaled, axes=1).reshape(len(power), -1, _GROUP).sum(axis=2)
    # Bound leakage from single loud tones before pooling adjacent cells.
    limited = xp.minimum(cells, 4 * _GROUP)
    outputs = []
    for duration, width in _BOXES:
        if duration > rows or width > cells.shape[1]:
            continue
        step = max(1, duration // 2)
        stride = max(1, width // 2)
        # Adjacent half-boxes, avoiding a prefix sum over a long recording.
        z = cells if width == 1 else limited
        n = len(cells) if duration == 1 else rows // step
        m = cells.shape[1] // stride
        grid = z[: n * step, : m * stride].reshape(n, step, m, stride).sum(axis=(1, 3))
        if duration > 1:
            grid = grid[1:] + grid[:-1]
        if width > 1:
            grid = grid[:, 1:] + grid[:, :-1]
        count = duration * width * _GROUP
        # Upper tail of a sum of count independent unit exponentials.
        # Cube-root normal approximation, calibrated on generated noise.
        threshold = count * (1 - 1 / (9 * count) + 6.6 / (3 * math.sqrt(count))) ** 3
        t, f = xp.nonzero(grid > threshold)
        level = grid[t, f] / count
        outputs.append(
            xp.stack(
                (t * step, t * step + duration, f * stride, (f * stride + width), level), axis=1
            )
        )
    selected = xp.concatenate(outputs)
    return np.asarray(selected if xp is np else xp.asnumpy(selected), dtype=np.float64)


class Scanner:
    """One capture at a time. Feed consecutive new samples and finish once at EOF."""

    def __init__(self, rate_hz: int, *, xp: Any = np):
        if rate_hz < 8000 or rate_hz % 8000:
            raise ValueError("sample rate must be a positive multiple of 8000 Hz")
        self.bins = rate_hz // 1000
        self.buf = np.empty((_BLOCK + 2 * _CONTEXT) * self.bins, np.complex64)
        self.filled = self.offset = 0
        self.done = False
        self.xp = xp

    def _emit(self, last: bool) -> NDArray[np.float64]:
        offset, filled, bins = self.offset, self.filled, self.bins
        windows = _search(self.xp.asarray(self.buf[:filled]), bins, self.xp)
        middle = (windows[:, 0] + windows[:, 1]) / 2
        use = (middle >= _CONTEXT) if offset else np.ones(len(middle), dtype=bool)
        if not last:
            use &= middle < _BLOCK + _CONTEXT
        windows = windows[use]
        windows[:, :2] *= bins
        windows[windows[:, 1] > filled, :2] = filled - bins, filled
        windows[:, :2] += offset
        windows[:, 2:4] = (windows[:, 2:4] * _GROUP - bins / 2) * 1000
        windows[:, 4] = 10 * np.log10(windows[:, 4])
        return windows

    def feed(self, block: NDArray[np.complex64]) -> Iterator[NDArray[np.float64]]:
        if self.done or block.ndim != 1 or not np.isfinite(block).all():
            raise ValueError("expected finite one-dimensional samples before EOF")
        index = 0
        while index < len(block):
            take = min(len(block) - index, len(self.buf) - self.filled)
            self.buf[self.filled : self.filled + take] = block[index : index + take]
            self.filled += take
            index += take
            if self.filled == len(self.buf):
                yield self._emit(False)
                self.offset += _BLOCK * self.bins
                self.filled -= _BLOCK * self.bins
                self.buf[: self.filled] = self.buf[-self.filled :]

    def finish(self) -> NDArray[np.float64]:
        if self.done or self.filled < 2 * self.bins:
            raise ValueError("expected at least two milliseconds and a single EOF")
        self.done = True
        return self._emit(True)


def scan_batches(
    blocks: Iterable[NDArray[np.complex64]], rate_hz: int, *, xp: Any = np
) -> Iterator[NDArray[np.float64]]:
    """Yield arrays of overlapping windows, one per analysis block.

    Columns are start and exclusive stop in samples, low and high Hz
    relative to centre, and dB above the normalised local noise level.
    The first four columns are integral. Empty blocks have shape (0, 5).

    The one-ms FFT must contain a multiple of eight bins. Hold back context on
    both sides of internal boundaries. A recording shorter than two ms has
    insufficient background and is rejected. A final partial ms is covered by
    a single one-ms window ending at EOF.
    """
    scanner = Scanner(rate_hz, xp=xp)
    for block in blocks:
        yield from scanner.feed(block)
    yield scanner.finish()


def scan(blocks: Iterable[NDArray[np.complex64]], rate_hz: int, *, xp: Any = np) -> Iterator[Burst]:
    """Stream individual marks. Use scan_batches for dense recordings."""
    for batch in scan_batches(blocks, rate_hz, xp=xp):
        for start, stop, lo, hi, db in batch:
            yield Burst(int(start), int(stop), float(lo), float(hi), float(db))
