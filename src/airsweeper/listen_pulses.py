"""Measured short-range formats. No payload or checksum is inferred from repeats."""

from dataclasses import dataclass

import numpy as np
from scipy import ndimage, signal

from airsweeper.detectors import srd

NAME = "listen_pulses"
VERSION = 1
MODES = ("repeated-ppm", "fsk-30000", "fsk-2504")


@dataclass(frozen=True)
class _Format:
    bits: int
    high: int
    short: int
    long: int
    separator: int
    tolerance: int


_FORMATS = (_Format(36, 490, 980, 1950, 3900, 180), _Format(24, 240, 278, 636, 1820, 85))


def _rows(starts, ends, fs, fmt):
    high = (ends - starts) * (1e6 / fs)
    gap = (starts[1:] - ends[:-1]) * (1e6 / fs)
    n = fmt.bits
    sep = np.flatnonzero(abs(gap - fmt.separator) < fmt.separator * 0.23)
    # A cut can begin on the first data pulse or end on the last separator
    # pulse, before the gap itself. Neither end needs a preceding full row.
    previous = np.empty(0, dtype=bool)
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


def _ppm(x, fs, taps):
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
            z = y[a:b]
            offset = np.angle(np.vdot(z[:-1], z[1:])) * fs / (2 * np.pi)
            yield a, fmt.bits, round(float(offset))


_SYNC = np.unpackbits(np.array([0x2D, 0xD4], dtype="u1")).tobytes()
_BAUD = 30_000


def _fsk(x, fs):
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
            yield a, offset, length


def read(iq, rate, mode):
    if mode not in MODES:
        raise ValueError("unknown pulse format")
    x = np.asarray(iq, dtype=np.complex64)
    if mode == "fsk-2504":
        if rate < 250000:
            return
        step = round(rate)
        for i in range(0, len(x), step):
            part = x[i : i + step + round(0.002 * rate)]
            if len(part) >= 0.0016 * rate:
                for t, check, row in _pattern(part, rate):
                    if t < 1:
                        yield (i / rate) + t, check, row
        return
    ppm = mode == "repeated-ppm"
    if rate < (80000 if ppm else 125000):
        return
    if ppm:
        taps = signal.firwin(round(rate / 4000) | 1, 24000, fs=rate).astype("f4")
    step = round(rate)
    overlap = round((0.32 if ppm else 0.015) * rate)
    for i in range(0, len(x), step):
        part = x[i : i + step + overlap]
        if len(part) < rate * (0.035 if ppm else 0.009):
            break
        if ppm:
            for start, bits, offset in _ppm(part, rate, taps):
                if start < step:
                    yield (
                        float((i + start) / rate),
                        None,
                        {
                            "certainty": "measured",
                            "modulation": "OOK",
                            "row_bits": bits,
                            "minimum_copies": 3,
                            "offset_hz": offset,
                        },
                    )
        else:
            for start, offset, length in _fsk(part, rate):
                if start < step:
                    yield (
                        float((i + start) / rate),
                        None,
                        {
                            "certainty": "measured",
                            "modulation": "2-FSK",
                            "symbol_rate": _BAUD,
                            "sync": "2DD4",
                            "length": length,
                            "offset_hz": round(offset),
                        },
                    )


def _pattern(x, rate):
    # The shorter packet can sit below another transmitter's envelope threshold.
    # Search at every phase on a five-sample clock, independent of burst power.
    if rate != 500000:
        x = signal.resample_poly(x, 500000, rate)
    taps = signal.firwin(37, 103000, fs=500000).astype("f4")
    y = signal.oaconvolve(x, taps, mode="same")
    track = ndimage.uniform_filter1d(np.angle(y[1:] * y[:-1].conj()) * (500000 / (2 * np.pi)), 4)
    prefix = np.unpackbits(np.array([0x25, 0x04], dtype="u1")).tobytes()
    hits = []
    for phase in range(5):
        v = track[phase::5]
        stream = (v > 0).tobytes()
        pos = stream.find(prefix, 32)
        while pos >= 0:
            first = pos - 32
            if next(srd._pattern(v[first : first + 160]), None):
                hits.append((phase + first * 5) / 500000)
            pos = stream.find(prefix, pos + 1)
    last = -1.0
    for t in sorted(hits):
        if t - last > 0.00001:
            yield (
                t,
                None,
                {
                    "certainty": "measured",
                    "modulation": "2-FSK",
                    "symbol_rate": 100000,
                    "frame_bits": 128,
                    "sync": "2504",
                },
            )
            last = t
