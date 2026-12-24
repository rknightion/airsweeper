"""Measured pulse and FSK formats without a published standard or a verified checksum.

Only the relative pulse lengths, symbol timing and frame structure are tested. No fixed
radio channel, device identity, transmitted row or payload enters the result.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage, signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact

type IQ = NDArray[np.complex64]


@dataclass(frozen=True)
class _Format:
    bits: int
    high: int
    short: int
    long: int
    separator: int
    tolerance: int


_FORMATS = (_Format(36, 490, 980, 1950, 3900, 180), _Format(24, 240, 278, 636, 1820, 85))


def _rows(starts: NDArray, ends: NDArray, fs: int, fmt: _Format) -> Iterator[tuple[int, int]]:
    high = (ends - starts) * (1e6 / fs)
    gap = (starts[1:] - ends[:-1]) * (1e6 / fs)
    n = fmt.bits
    sep = np.flatnonzero(abs(gap - fmt.separator) < fmt.separator * 0.23)
    # A cut can begin on the first data pulse or end on the last separator
    # pulse, before the gap itself. Neither end needs a preceding full row.
    previous = np.empty(0, bool)
    first = 0
    last = None
    copies = 0
    for j in np.r_[sep, len(gap)]:
        i = j - n
        if i < 0:
            continue
        g = gap[i:j]
        if np.any(abs(high[i : j + 1] - fmt.high) > fmt.high * 0.36):
            continue
        if np.any(np.minimum(abs(g - fmt.short), abs(g - fmt.long)) > fmt.tolerance):
            continue
        bits = g > (fmt.short + fmt.long) / 2
        if bits.all() or not bits.any():
            continue
        if last is not None and i == last + 1 and np.array_equal(previous, bits):
            copies += 1
        else:
            first = i
            copies = 1
        previous, last = bits, j
        if copies == 3:
            yield starts[first], ends[j]


def _ppm(x: IQ, fs: int) -> Iterator[str]:
    if fs < 20_000 or x.size < 0.035 * fs:
        return
    taps = signal.firwin(max(9, round(fs / 4000)) | 1, min(24_000, 0.44 * fs), fs=fs).astype(
        np.float32
    )
    y = signal.fftconvolve(x, taps, mode="same")
    power = ndimage.uniform_filter1d(abs(y) ** 2, max(1, round(52e-6 * fs)))
    low, high = np.percentile(power, [8, 99.6])
    if high <= 7 * low:
        return
    mask = power > low + 0.31 * (high - low)
    mask = ndimage.binary_closing(mask, iterations=max(1, round(14e-6 * fs)))
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)
    edges = edges[np.diff(edges, axis=1)[:, 0] >= 44e-6 * fs]
    starts, ends = edges.T
    for fmt in _FORMATS:
        for a, b in _rows(starts, ends, fs, fmt):
            # Reject traces that survive the filter only through leakage.
            if np.vdot(y[a:b], y[a:b]).real < 0.10 * np.vdot(x[a:b], x[a:b]).real:
                continue
            yield f"ppm-{fmt.bits}"
            break


_SYNC = np.unpackbits(np.array([0x2D, 0xD4], dtype="u1")).tobytes()
_BAUD = 30_000


def _framed(x: IQ, fs: int) -> Iterator[str]:
    if fs < 125_000 or len(x) < 0.009 * fs:
        return
    step = fs / _BAUD
    taps = signal.firwin(round(fs / 7500) | 1, 45_000, fs=fs).astype("f4")
    y = signal.fftconvolve(x, taps, mode="same")
    power = ndimage.uniform_filter1d(abs(y) ** 2, round(3 * step))
    floor = np.percentile(power, 10)
    active = ndimage.binary_closing(power > 8 * floor, iterations=round(2 * step))
    edges = np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2)
    for lo, hi in edges:
        if not 270 * step < hi - lo < 360 * step:
            continue
        if np.vdot(y[lo:hi], y[lo:hi]).real < 0.18 * np.vdot(x[lo:hi], x[lo:hi]).real:
            continue
        # Refine both ends against the plateau to limit dependence on SNR.
        level = np.median(power[lo:hi]) * 0.26
        ix = np.flatnonzero(power[lo:hi] > level)
        if not len(ix):
            continue
        a, b = lo + ix[0], lo + ix[-1] + 1
        fm = np.angle(y[a + 1 : b] * y[a : b - 1].conj()) * fs / (2 * np.pi)
        fm = ndimage.uniform_filter1d(fm, round(step * 0.69))
        i = np.arange(len(fm) - 1)
        phase = np.angle(np.sum(abs(np.diff(fm)) * np.exp(2j * np.pi * i / step)))
        ticks = np.arange((phase / (2 * np.pi) + 0.5) % 1 * step, len(fm) - 1, step)
        z = fm[ticks.round().astype(int)]
        u = z[:60]
        offset = float(np.mean(u))
        if abs(offset) > 11_000 or not 12_000 < np.mean(abs(u - offset)) < 28_000:
            continue
        bits = z > offset
        sync = bits.tobytes().find(_SYNC, 60, 84)
        if sync < 0 or np.count_nonzero(np.diff(bits[:sync])) < sync - 4:
            continue
        length = int(np.packbits(bits[sync + 16 : sync + 24])[0])
        if length in (25, 28) and abs(len(bits) - sync - 24 - length * 8) <= 6:
            yield "fsk-length-30k"
            return


RATE = 25000


def _clock(d: NDArray) -> bool:
    # Score the coherence of zero crossings without assuming the data or sync.
    lo, hi = np.percentile(d, (15, 85))
    if not 2850 < hi - lo < 6800:
        return False
    offset = (lo + hi) / 2
    state = ndimage.median_filter(ndimage.uniform_filter1d(d, 3) > offset, 3)
    edges = np.flatnonzero(np.diff(state))
    if len(edges) < len(d) / 24:
        return False
    rates = np.arange(4940, 5061, 5)
    score = abs(np.exp(2j * np.pi / RATE * rates[:, None] * edges).mean(1))
    return bool(score.max() >= 0.36)


def _pairs(iq: IQ, fs: int) -> Iterator[str]:
    """Require both burst lengths, two fitted symbol clocks and a second pair."""
    x = np.asarray(iq, np.complex64)
    if fs < 16000 or len(x) < 0.54 * fs:
        return
    if int(fs) != RATE:
        g = math.gcd(RATE, int(fs))
        x = signal.resample_poly(x, RATE // g, int(fs) // g)
    x = signal.oaconvolve(x, signal.firwin(91, 6000, fs=RATE).astype(np.float32), mode="same")
    power = (abs(x[: len(x) // 25 * 25]) ** 2).reshape(-1, 25).mean(1)
    active = np.flatnonzero(power > 3.2 * np.percentile(power, 15))
    if not len(active):
        return
    bursts = []
    for block in np.split(active, np.flatnonzero(np.diff(active) > 3) + 1):
        start, stop = int(block[0]), int(block[-1]) + 1
        duration = stop - start
        if not (10 <= duration <= 18 or 28 <= duration <= 37):
            continue
        y = x[(start + 1) * 25 : (stop - 1) * 25]
        if _clock(np.angle(y[1:] * y[:-1].conj()) * (RATE / (2 * np.pi))):
            bursts.append((start, duration))
    pairs = [
        p for p, q in pairwise(bursts) if p[1] >= 28 and q[1] <= 18 and 36 <= q[0] - p[0] <= 42
    ]
    for i, (t, _) in enumerate(pairs):
        for other, _ in pairs[i + 1 : i + 9]:
            dt = other - t
            cycles = round(dt / 500)
            if 1 <= cycles <= 8 and abs(dt - 500 * cycles) <= 3 + 5 * cycles:
                yield "fsk-pairs"
                return


class BurstFormats:
    name = "burst-formats"
    version = 1
    types = ("ppm-24", "ppm-36", "fsk-pairs", "fsk-length-30k")
    scope: Literal["channel"] = "channel"
    needs = ()
    facts: Mapping[str, Fact] = {}

    def wants(self, candidate: Candidate) -> bool:
        return candidate.width_hz <= 140_000 and candidate.on_air_s >= 0.008

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        rate = subject.rate_hz
        found: set[str] = set()
        for piece in subject.pieces:
            x = subject.iq[piece]
            if rate <= 100_000:
                found.update(_pairs(x, rate))
            for start in range(0, len(x), rate):
                window = x[start : start + round(rate * 1.32)]
                if subject.candidate.width_hz <= 50_000:
                    found.update(_ppm(window, rate))
                if rate >= 125_000:
                    found.update(_framed(window, rate))
        for key in sorted(found):
            yield Evidence(key, Certainty.MEASURED, 0.8, {})


DETECTORS = (BurstFormats(),)
