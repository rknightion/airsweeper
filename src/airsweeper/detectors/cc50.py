"""Coherent 50 kbaud FSK with the TI CC1101 variable length packet format.

The CC1101 data sheet describes the repeated sync, whitening and packet CRC.
No specific sync value or product is assumed. Even before the two spectral
line tests, 21 transitions out of 23, repeated 16 bits and CRC-16 give
at most 277 / 2**55 per random start. Limit the number of trials per cut.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.detectors.srd import _cc_fast, _Frame
from airsweeper.model import Candidate, Certainty, Evidence, Fact

RATE = 50000


def _packets(x: NDArray, fs: int) -> Iterator[_Frame]:
    size = fft.next_fast_len(8 * len(x))
    p = abs(fft.fft(x, size))
    centre = round(size * RATE / (2 * fs))
    radius = centre // 3
    peaks = np.array([j - radius + p[j - radius : j + radius].argmax() for j in (-centre, centre)])
    freq = peaks * fs / size
    if (
        abs(freq[1] - freq[0] - RATE) > 150
        or min(p[peaks]) ** 2 < 0.025 * len(x) * np.vdot(x, x).real
    ):
        return
    # At modulation index one both tones return to the same relative
    # phase at each boundary. Project onto both and integrate over a symbol.
    n = np.arange(len(x))
    base = x * np.exp((-2j * np.pi / fs) * freq[:, None] * n)
    low, high = (base / base.mean(1)[:, None]).real
    step = fs / RATE
    ticks = np.arange(0, len(x) - step, step)[None, :] + np.arange(12)[:, None] * step / 12
    soft = np.diff(np.interp(ticks, n, (high - low).cumsum()), axis=1)
    power = np.diff(np.interp(ticks, n, (abs(x) ** 2).cumsum()), axis=1)
    for j in np.argsort(-np.mean(abs(soft), axis=1))[:3]:
        frames = [f for f in _cc_fast(soft[j], power[j]) if f.checked]
        if frames:
            yield from frames
            return


def _packet(x: NDArray, fs: int) -> _Frame | None:
    return next(_packets(x, fs), None)


def _read(x: NDArray, fs: int) -> int | None:
    return frame.size if (frame := _packet(x, fs)) else None


def _ranges(x, fs):
    power = ndimage.uniform_filter1d(abs(x) ** 2, round(0.0001 * fs))
    peak = ndimage.maximum_filter1d(power, round(0.012 * fs))
    mask = power > np.maximum(0.32 * peak, 2 * np.percentile(power, 10))
    on = ndimage.maximum_filter1d(mask, round(0.00022 * fs))
    for a, b in np.flatnonzero(np.diff(np.r_[False, on, False])).reshape(-1, 2):
        if not 0.002 * fs < b - a < 0.045 * fs:
            continue
        yield a, b


class Cc50:
    name = "cc50"
    version = 1
    types = ("cc-50000",)
    scope: Literal["channel"] = "channel"
    needs = ()
    facts: Mapping[str, Fact] = {"frames": Fact(unit="frames", low=1, high=32)}

    def wants(self, candidate: Candidate) -> bool:
        return 40000 <= candidate.width_hz <= 200000 and candidate.on_air_s >= 0.002

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        fs = subject.rate_hz
        if fs < 125000:
            return
        checked = tried = 0
        for piece in subject.pieces:
            x = subject.iq[piece]
            if len(x) < 0.002 * fs:
                continue
            for a, b in _ranges(x, fs):
                tried += 1
                checked += _read(x[a:b], fs) is not None
                if tried >= 32:
                    break
            if tried >= 32:
                break
        if checked:
            yield Evidence("cc-50000", Certainty.DECODED, 0.95, {"frames": checked})


DETECTORS = (Cc50(),)
