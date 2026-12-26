"""Measured pulse and FSK formats without a published standard or a verified checksum.

The row lengths and high, short, long and separator times in _FORMATS are empirical
(microseconds). For comparison rtl_433 src/devices/nexus.c describes similar 36-bit
PPM timing. Timing alone cannot establish Nexus identity. The 24-bit variant and
both FSK formats have no confirmed public match.

The measured fast FSK layout has about 64 alternating symbols at 30 kbaud, roughly
19 kHz deviation, a 2DD4 marker and a length of 25 or 28 octets. The measured slow
layout has a 5 kbaud clock, roughly 4.6 kHz tone separation, bursts near 32 and
14 ms starting 39 ms apart and a half-second repeat. All tolerances, repeat minima,
clock search bounds, confidence scores, filter settings, sampling rates, analysis
windows and power gates are detector choices. None is a protocol requirement.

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


def _ppm_taps(fs: int) -> NDArray[np.float32]:
    return signal.firwin(max(9, round(fs / 4000)) | 1, min(24_000, 0.44 * fs), fs=fs).astype(
        np.float32
    )


def _ppm_bursts(
    x: IQ, fs: int, taps: NDArray[np.float32], *, first_per_format: bool = False
) -> Iterator[tuple[int, int, int]]:
    """Yield sample starts, row sizes and carrier offsets in Hz, grouped by format."""
    if x.size < 0.035 * fs:
        return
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
            z = y[a:b]
            if np.vdot(z, z).real < 0.10 * np.vdot(x[a:b], x[a:b]).real:
                continue
            offset = np.angle(np.vdot(z[:-1], z[1:])) * fs / (2 * np.pi)
            yield int(a), fmt.bits, round(float(offset))
            if first_per_format:
                break


_SYNC = np.unpackbits(np.array([0x2D, 0xD4], dtype="u1")).tobytes()
_BAUD = 30_000


def _fsk_bursts(x: IQ, fs: int) -> Iterator[tuple[int, float, int]]:
    """Yield sample starts, carrier offsets in Hz and byte lengths for 30 kbaud bursts."""
    if len(x) < 0.009 * fs:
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
            yield int(a), offset, length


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


def _bursts(iq: IQ, fs: int) -> Iterator[tuple[int, int]]:
    """Yield clock-qualified starts and durations in milliseconds within one piece."""
    x = np.asarray(iq, np.complex64)
    if fs < 16000 or len(x) < 0.010 * fs:
        return
    if int(fs) != RATE:
        g = math.gcd(RATE, int(fs))
        x = signal.resample_poly(x, RATE // g, int(fs) // g)
    x = signal.oaconvolve(x, signal.firwin(91, 6000, fs=RATE).astype(np.float32), mode="same")
    power = (abs(x[: len(x) // 25 * 25]) ** 2).reshape(-1, 25).mean(1)
    # Keep filter ringing out of the burst edges when the quiet interval is silent.
    threshold = max(3.2 * np.percentile(power, 15), 0.005 * np.percentile(power, 99))
    active = np.flatnonzero(power > threshold)
    if not len(active):
        return
    for block in np.split(active, np.flatnonzero(np.diff(active) > 3) + 1):
        start, stop = int(block[0]), int(block[-1]) + 1
        duration = stop - start
        if not (10 <= duration <= 18 or 28 <= duration <= 37):
            continue
        y = x[(start + 1) * 25 : (stop - 1) * 25]
        if _clock(np.angle(y[1:] * y[:-1].conj()) * (RATE / (2 * np.pi))):
            yield start, duration


def _pairs(bursts: list[tuple[int, int]]) -> Iterator[str]:
    """Match pairs in recording time, including gaps between retained pieces."""
    bursts.sort()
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
    version = 2
    types = ("ppm-24", "ppm-36", "fsk-pairs", "fsk-length-30k")
    scope: Literal["channel"] = "channel"
    needs = ()
    facts: Mapping[str, Fact] = {}

    def wants(self, candidate: Candidate) -> bool:
        return candidate.width_hz <= 140_000 and candidate.on_air_s >= 0.008

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        rate = subject.rate_hz
        taps = _ppm_taps(rate) if rate >= 20_000 and subject.candidate.width_hz <= 50_000 else None
        found: set[str] = set()
        bursts: list[tuple[int, int]] = []
        for piece, span in zip(subject.pieces, subject.times, strict=True):
            x = subject.iq[piece]
            if rate <= 100_000:
                origin = round(span.start * 1000)
                bursts.extend((origin + t, duration) for t, duration in _bursts(x, rate))
            for start in range(0, len(x), rate):
                window = x[start : start + round(rate * 1.32)]
                if taps is not None:
                    for _, bits, _ in _ppm_bursts(window, rate, taps, first_per_format=True):
                        found.add(f"ppm-{bits}")
                if rate >= 100_000 and next(_fsk_bursts(window, rate), None) is not None:
                    found.add("fsk-length-30k")
        found.update(_pairs(bursts))
        for key in sorted(found):
            yield Evidence(key, Certainty.MEASURED, 0.8, {})


DETECTORS = (BurstFormats(),)
