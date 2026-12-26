"""Measured short-range formats. No payload or checksum is inferred from repeats."""

import numpy as np
from scipy import ndimage, signal

from airsweeper.detectors import burst_formats, srd

NAME = "listen_pulses"
VERSION = 1
MODES = ("repeated-ppm", "fsk-30000", "fsk-2504")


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
    taps = burst_formats._ppm_taps(rate) if ppm else None
    step = round(rate)
    overlap = round((0.32 if ppm else 0.015) * rate)
    for i in range(0, len(x), step):
        part = x[i : i + step + overlap]
        if len(part) < rate * (0.035 if ppm else 0.009):
            break
        if taps is not None:
            for start, bits, offset in burst_formats._ppm_bursts(part, rate, taps):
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
            for start, offset, length in burst_formats._fsk_bursts(part, rate):
                if start < step:
                    yield (
                        float((i + start) / rate),
                        None,
                        {
                            "certainty": "measured",
                            "modulation": "2-FSK",
                            "symbol_rate": burst_formats._BAUD,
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
