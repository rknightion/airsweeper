"""Signalling tones on FM or AM voice channels: DTMF, and the five-tone systems ZVEI, CCIR and EEA.

DTMF pairs are ITU-T Q.23. The limits on time, frequency and level difference follow the receivers listed in Q.24. The
tone tables of the five-tone systems are the ones that multimon-ng and the Wikipedia article "Selcall" agree on. CCIR
and EEA share their number tones, so the length of a tone tells them apart: 100 ms
(Wikipedia, "CCIR (selcall)", after ITU-R M.257, which was withdrawn and has not been read), 40 ms, and 70 ms for ZVEI.

The number of tones is reported, and never which digits they stand for.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact, score_count

RATE = 8000
HOP = 40  # 5 ms
WINDOW = 200  # 25 ms: shorter than any tone, and long enough to part tones 70 Hz from each other
SIZE = 512
STEP_HZ = RATE / SIZE
SPREAD = 6  # bins on each side that hold a windowed tone
NEEDED = 3

LOW = np.array([697.0, 770, 852, 941])
HIGH = np.array([1209.0, 1336, 1477, 1633])


@dataclass(frozen=True, slots=True)
class _System:
    tones: NDArray[np.float64]
    shortest_s: float
    longest_s: float


_SHARED = (1981, 1124, 1197, 1275, 1358, 1446, 1540, 1640, 1747, 1860, 1055, 930, 2400, 991)
_CCIR = np.sort(np.array([*_SHARED, 2110, 2247], float))
# ZVEI 1, 2 and 3 and the Polish set differ only in what they send for A to F
_ZVEI = (2400, 1060, 1160, 1270, 1400, 1530, 1670, 1830, 2000, 2200, 2800, 810, 970, 885, 2600, 680)
SYSTEMS = {
    "zvei": _System(np.sort(np.array([*_ZVEI, 740, 825], float)), 0.057, 0.082),
    "ccir": _System(_CCIR, 0.085, 0.12),
    "eea": _System(_CCIR, 0.028, 0.052),
}

type Floats = NDArray[np.floating]


class _Spectra:
    """Short spectra of the audio, 5 ms apart."""

    def __init__(self, audio: NDArray[np.float32]) -> None:
        frames = np.lib.stride_tricks.sliding_window_view(audio, WINDOW)[::HOP]
        frames = frames - frames.mean(axis=1, keepdims=True)
        window = np.hanning(WINDOW).astype(np.float32)
        self.power = np.abs(fft.rfft(frames * window, SIZE, axis=1)) ** 2
        self.total = np.maximum(self.power[:, 20:220].sum(axis=1), 1e-12)  # 310 to 3,430 Hz

    def strongest(self, low_hz: float, high_hz: float) -> tuple[Floats, Floats]:
        """Frequency of the strongest tone in a band, and its share of all the audio."""
        first, last = round(low_hz / STEP_HZ), round(high_hz / STEP_HZ)
        top = first + np.argmax(self.power[:, first : last + 1], axis=1)
        rows = np.arange(top.size)
        left, middle, right = (np.log(self.power[rows, top + k] + 1e-20) for k in (-1, 0, 1))
        bend = np.minimum(left - 2 * middle + right, -1e-9)
        hz = (top + np.clip(0.5 * (left - right) / bend, -0.5, 0.5)) * STEP_HZ
        sums = np.concatenate([np.zeros((top.size, 1)), np.cumsum(self.power, axis=1)], axis=1)
        inside = sums[rows, top + SPREAD + 1] - sums[rows, np.maximum(top - SPREAD, 0)]
        return hz, inside / self.total


def _nearest(hz: Floats, tones: NDArray[np.float64]) -> tuple[NDArray[np.intp], Floats]:
    """The closest tone and how far off it is, as a share of its frequency."""
    away = np.abs(hz[:, None] / tones - 1)
    index = np.argmin(away, axis=1)
    return index, away[np.arange(hz.size), index]


def _runs(labels: NDArray[np.intp]) -> list[tuple[int, int, int]]:
    """Label, first frame and end of each stretch with one label. -1 is no label."""
    edges = np.flatnonzero(np.diff(labels)) + 1
    bounds = [0, *edges.tolist(), labels.size]
    return [(int(labels[a]), a, b) for a, b in itertools.pairwise(bounds) if labels[a] >= 0]


def _in_turn(spectra: _Spectra, system: _System) -> tuple[int, int]:
    """Longest row of tones that follow each other with no gap at the right length, and all such tones."""
    hz, share = spectra.strongest(600, 2900)
    index, away = _nearest(hz, system.tones)
    # a frame across two tones is allowed to be poorer, or a 40 ms tone would vanish
    runs = _runs(np.where((away < 0.02) & (share > 0.45), index, -1))
    clean = (away < 0.012) & (share > 0.75)
    runs = [run for run in runs if run[2] - run[1] >= 3 and clean[run[1] : run[2]].sum() >= 2]
    best = total = 0
    chain = 0
    for k, (_, first, last) in enumerate(runs):
        joined = k > 0 and first - runs[k - 1][2] <= 4
        follows = k + 1 < len(runs) and runs[k + 1][1] - last <= 4
        # measure to the middle of each change of tone; at the ends the window reaches out of the tone
        begin = (first + runs[k - 1][2]) / 2 if joined else first
        end = (last + runs[k + 1][1]) / 2 if follows else last
        length = (end - begin) * HOP / RATE
        right = system.shortest_s <= length <= system.longest_s
        if not joined:
            if chain >= NEEDED:
                total += chain
            chain = 0
        if right:
            chain += 1
        elif joined or not follows:  # only the first tone of a call may be long
            if chain >= NEEDED:
                total += chain
            chain = 0
        best = max(best, chain)
    return best, total + (chain if chain >= NEEDED else 0)


class SelectiveCall:
    name = "selcall"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("zvei", "ccir", "eea")
    needs: tuple[str, ...] = ()
    facts = {"tones": Fact("tones", NEEDED, 10_000)}  # noqa: RUF012 - the interface asks for this

    def wants(self, candidate: Candidate) -> bool:
        return _wants(candidate)

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        for spectra in _audio(subject):
            found = {name: _in_turn(spectra, system) for name, system in SYSTEMS.items()}
            name = max(found, key=lambda key: found[key])
            best, total = found[name]
            if best >= NEEDED:
                score = score_count(total, NEEDED)
                yield Evidence(name, Certainty.MEASURED, score, {"tones": total})
                return


class Dtmf:
    name = "dtmf"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("dtmf",)
    needs: tuple[str, ...] = ()
    facts = {"tones": Fact("tones", NEEDED, 10_000)}  # noqa: RUF012 - the interface asks for this

    SHORTEST = 6  # frames, for the 40 ms that every receiver in Q.24 accepts
    LONGEST = 200
    PAUSE = 3  # frames; the window fills part of a 30 ms pause
    APART = 600  # frames between the pairs of one call

    def wants(self, candidate: Candidate) -> bool:
        return _wants(candidate)

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        for spectra in _audio(subject):
            count = self._count(spectra)
            if count >= NEEDED:
                score = score_count(count, NEEDED)
                yield Evidence("dtmf", Certainty.MEASURED, score, {"tones": count})
                return

    def _count(self, spectra: _Spectra) -> int:
        """Pairs in the longest call."""
        low_hz, low = spectra.strongest(640, 1010)
        high_hz, high = spectra.strongest(1140, 1720)
        row, low_away = _nearest(low_hz, LOW)
        column, high_away = _nearest(high_hz, HIGH)
        level = np.abs(10 * np.log10(np.maximum(low, 1e-9) / np.maximum(high, 1e-9)))
        pair = (low_away < 0.018) & (high_away < 0.018) & (low + high > 0.6) & (level < 10)
        runs = _runs(np.where(pair, row * 4 + column, -1))
        runs = [run for run in runs if self.SHORTEST <= run[2] - run[1] <= self.LONGEST]
        best = chain = 0
        end = -np.inf
        for _, first, last in runs:
            gap = first - end
            chain = chain + 1 if self.PAUSE <= gap <= self.APART else 1
            best = max(best, chain)
            end = last
        return best


def _wants(candidate: Candidate) -> bool:
    return 1_500 <= candidate.width_hz <= 30_000 and candidate.on_air_s >= 0.12


def _audio(channel: Channel) -> Iterable[_Spectra]:
    """FM first. AM only when the strength changes, because an FM signal has no audio there."""
    if channel.seconds < 2 * WINDOW / RATE:
        return
    yield _Spectra(channel.audio_fm(RATE))
    strength = channel.envelope[channel.active]
    if strength.size and strength.std() > 0.1 * strength.mean():
        yield _Spectra(channel.audio_am(RATE))


DETECTORS = (SelectiveCall(), Dtmf())
