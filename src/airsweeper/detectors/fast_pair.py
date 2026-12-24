"""Measure repeated headers in high-index binary FSK.

There is no assumed standard, sync value or radio channel. The modulation
hypothesis is one turn of relative phase per symbol. The two narrow lines
then give both the carrier and the clock, even for a fractional sample rate.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact

BAUD = 76_800
type IQ = NDArray[np.complex64]


def _header(x: IQ, fs: int, edge: int) -> NDArray | None:
    # Fit each line independently. A two-tone interferer must also pass the
    # alternating preamble, non-periodic header and repeat tests below.
    size = 1 << (8 * len(x) - 1).bit_length()
    spectrum = abs(np.fft.fft(x, size))
    lo, hi = round(0.05 * BAUD * size / fs), round(0.95 * BAUD * size / fs)
    peaks = np.array([spectrum[-hi:-lo].argmax() - hi, spectrum[lo:hi].argmax() + lo])
    freq = peaks * fs / size
    rate = freq[1] - freq[0]
    if abs(rate - BAUD) > 0.003 * BAUD:
        return None
    if min(spectrum[peaks]) ** 2 < 0.025 * len(x) * np.vdot(x, x).real:
        return None
    base = x * np.exp((-2j * np.pi / fs) * freq[:, None] * np.arange(len(x)))
    projections = (base / base.mean(axis=1)[:, None]).real
    integral = np.r_[0, np.cumsum(projections[1] - projections[0])]
    step = fs / rate
    # Integrate at quarter-symbol phases near the estimated rising edge.
    starts = edge + np.arange(-48, 145) * step / 4
    edges = starts[:, None] + np.arange(57) * step
    symbols = np.diff(np.interp(edges, np.arange(len(integral)), integral))
    pre = symbols[:, :24]
    score = pre[:, 1::2].sum(1) - pre[:, ::2].sum(1)
    best = abs(score).argmax()
    row = symbols[best] * np.sign(score[best]) > 0
    if np.count_nonzero(row[:24] == np.tile([False, True], 12)) < 22:
        return None
    word = row[24:]
    if not 8 <= word.sum() <= 24 or np.count_nonzero(word[:16] != word[16:]) < 5:
        return None
    return word


def _headers(x: IQ, fs: int) -> Iterator[NDArray]:
    if fs < 200_000 or x.size < 0.005 * fs:
        return
    power = ndimage.uniform_filter1d(abs(x) ** 2, round(fs * 0.0001))
    floor = np.percentile(power, 15)
    # Use a rolling power estimate so that a strong burst cannot hide the next one.
    peak = ndimage.maximum_filter1d(power, round(fs * 0.019))
    mask = power > np.maximum(floor * 1.9, floor + 0.23 * (peak - floor))
    active = ndimage.maximum_filter1d(mask, round(fs * 0.00025))
    edges = np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2)
    for a, b in edges:
        if not 0.0048 * fs <= b - a <= 0.010 * fs:
            continue
        start = max(0, a - round(0.00018 * fs))
        word = _header(x[start:b], fs, a - start + round(0.000125 * fs))
        if word is not None:
            yield word


class FastPair:
    name = "fast-pair"
    version = 1
    types = ("repeated-fsk-header",)
    scope: Literal["channel"] = "channel"
    needs = ()
    facts: Mapping[str, Fact] = {}

    def wants(self, candidate: Candidate) -> bool:
        return 60_000 <= candidate.width_hz <= 260_000 and candidate.on_air_s >= 0.009

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        previous: list[NDArray] = []
        for piece in subject.pieces:
            for word in _headers(subject.iq[piece], subject.rate_hz):
                if any(np.count_nonzero(word != old) <= 4 for old in previous):
                    yield Evidence(self.types[0], Certainty.MEASURED, 0.8, {})
                    return
                previous.append(word)
                if len(previous) > 16:
                    previous.pop(0)


DETECTORS = (FastPair(),)
