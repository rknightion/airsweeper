"""Long-range radar near 1.3 GHz, and analogue wireless microphones.

Sources: ITU-R M.1463 table 1 (pulses of 0.4 to 410 us, 200 to 774 a second, steady or staggered,
0.5 to 2.5 MHz wide, antennas turning 5 to 15 times a minute with beams of 1.2 to 3.2 degrees) and
makers' data for microphones (pilot tone at 32.768 kHz from Shure and TOA, and 32.0 or 32.382 kHz
from Sony; peak deviation 40 to 48 kHz).

A radar pulse is far shorter than one row of the survey, so an average hides it. The radar detector
therefore reads the samples itself and adds a candidate of its own.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage, signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import Candidate, Certainty, Evidence, Fact, Span, score_count, score_db


@dataclass(frozen=True, slots=True)
class _Train:
    """Pulses that follow each other at a steady or a repeating staggered interval."""

    interval: float  # mean, in seconds
    staggered: bool
    times: NDArray[np.float64]

    @property
    def count(self) -> int:
        return self.times.size


class LongRangeRadar:
    name = "radar-l"
    version = 1
    scope: Literal["slice"] = "slice"
    types = ("radar-l",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "pulse": Fact("us", 0.3, 1_000),
        "repeat": Fact("pulses/s", 100, 2_000),
        "staggered": Fact(flag=True),
    }

    BAND_HZ = (1_215_000_000, 1_400_000_000)
    PART_HZ = 1_200_000  # the slice is examined in parts about as wide as a pulse
    BLOCK_S = 0.5
    READ_S = 13.0  # one turn of the slowest antenna
    READ_SAMPLES = 80_000_000
    LENGTHS_S = (0.8e-6, 3e-6, 12e-6, 45e-6, 100e-6, 400e-6)
    INTERVAL_S = (0.7e-3, 6e-3)
    TOLERANCE_S = 4e-6
    PULSES = 9

    def wants(self, candidate: Candidate) -> bool:
        # it finds radar by itself; these are the candidates that may turn out to be the same signal
        inside = self.BAND_HZ[0] <= candidate.centre_hz <= self.BAND_HZ[1]
        return inside and 200_000 <= candidate.width_hz <= 6_000_000

    def examine(self, subject: SliceSubject, context: Context) -> Iterable[Evidence]:
        rate = context.rate_hz
        low, high = context.centre_hz - rate / 2, context.centre_hz + rate / 2
        if high < self.BAND_HZ[0] or low > self.BAND_HZ[1]:
            return
        parts = max(1, round(rate / self.PART_HZ))
        limit = min(context.seconds, self.READ_S, self.READ_SAMPLES / rate)
        best: _Train | None = None
        at = 0.0
        while at < limit - 0.05:
            iq = subject.read(at, min(self.BLOCK_S, limit - at))
            rows = iq.size // parts
            split = fft.fft(iq[: rows * parts].reshape(rows, parts), axis=1)
            power = (split.real**2 + split.imag**2).astype(np.float32)
            for part in range(parts):
                train = self._train(power[:, part], rate / parts)
                if train and (best is None or train.count > best.count):
                    best = replace(train, times=train.times + at)
            at += self.BLOCK_S
        # a pulse can show in several parts, and a second radar in the same slice is rare
        if best is None:
            return
        new, pulse = self._describe(subject, context, best)
        same = [c for c in subject.candidates if self._overlap(c, new) > 0.6]
        for where in same or [new]:
            yield Evidence(
                "radar-l",
                Certainty.MEASURED,
                score_count(best.count, self.PULSES),
                {
                    "pulse": round(pulse * 1e6, 1),
                    "repeat": round(1 / best.interval, 1),
                    "staggered": best.staggered,
                },
                candidate=where,
            )

    @staticmethod
    def _overlap(a: Candidate, b: Candidate) -> float:
        shared = min(a.high_hz, b.high_hz) - max(a.low_hz, b.low_hz)
        return shared / max(a.width_hz, b.width_hz, 1)

    def _train(self, power: NDArray[np.float32], rate: float) -> _Train | None:
        """The longest run of equal pulses."""
        noise = float(np.median(power)) / np.log(2)
        if noise <= 0:
            return None
        best = None
        for length in self.LENGTHS_S:
            size = max(1, round(length * rate))
            smooth = ndimage.uniform_filter1d(power, size) if size > 1 else power
            # high enough that noise passes it about once in a second
            level = noise * (1 + 5.5 / np.sqrt(size) + 13 / size)
            hot = np.flatnonzero(smooth > level)
            if not 0 < hot.size < 0.3 * power.size:
                continue
            groups = np.split(hot, np.flatnonzero(np.diff(hot) > 0.4e-3 * rate) + 1)
            if len(groups) < self.PULSES:
                continue
            times, widths = [], []
            for group in groups:
                a, b = max(0, int(group[0]) - size), int(group[-1]) + size + 1
                part = np.maximum(power[a:b] - noise, 0)
                peak = smooth[group[0] : group[-1] + 1].max() - noise
                times.append(
                    (a + float(np.average(np.arange(part.size), weights=part + 1e-20))) / rate
                )
                widths.append(float(part.sum() / peak) / rate)
            train = self._run(np.array(times), np.array(widths))
            if train and (best is None or train.count > best.count):
                best = train
        return best

    def _run(self, times: NDArray[np.float64], widths: NDArray[np.float64]) -> _Train | None:
        gaps = np.diff(times)
        fits = (gaps > self.INTERVAL_S[0]) & (gaps < self.INTERVAL_S[1])
        best = None
        for cycle in range(1, 9):  # a staggered radar goes round a short list of intervals
            if gaps.size <= cycle + 4:
                break
            same = np.abs(gaps[cycle:] - gaps[:-cycle]) < self.TOLERANCE_S + 0.05 * np.median(
                widths
            )
            same &= fits[cycle:] & fits[:-cycle]
            edges = np.flatnonzero(np.diff(np.concatenate([[0], same.view(np.int8), [0]])))
            if not edges.size:
                continue
            k = int(np.argmax(edges[1::2] - edges[::2]))
            first, last = int(edges[2 * k]), int(edges[2 * k + 1]) + cycle  # gaps first to last - 1
            checks = last - first - cycle
            run = widths[first : last + 1]
            alike = float(np.mean(np.abs(run / np.median(run) - 1) < 0.35))
            spread = float(gaps[first:last].max() / gaps[first:last].min())
            if checks < self.PULSES - 2 or alike < 0.75 or spread > 2.5:
                continue
            count = last - first + 1
            if best is None or count > best.count + 2:  # the shorter cycle, unless it misses pulses
                interval = float(gaps[first:last].mean())
                usual = [float(np.median(gaps[first + i : last : cycle])) for i in range(cycle)]
                staggered = max(usual) > 1.01 * min(usual)
                best = _Train(interval, staggered, times[first : last + 1])
        return best

    def _describe(
        self, subject: SliceSubject, context: Context, train: _Train
    ) -> tuple[Candidate, float]:
        """Where the pulses are in frequency, and how long one is, from all pulses laid over each
        other.
        """
        rate = context.rate_hz
        begin = round(max(0.0, train.times[0] - 0.002) * rate) / rate
        start, stop = float(train.times[0]), float(train.times[-1])
        iq = subject.read(begin, stop - begin + 0.002)
        power = np.abs(iq) ** 2
        around = np.arange(-round(0.0006 * rate), round(0.0006 * rate))
        at = np.rint((train.times - begin) * rate).astype(int)[:, None] + around
        at = at[(at[:, 0] >= 0) & (at[:, -1] < iq.size)]
        shape = power[at].mean(axis=0) - np.median(power) / np.log(2)
        smooth = ndimage.uniform_filter1d(shape, max(1, round(4e-6 * rate)))
        # the length at half of the usual power inside the pulse
        first = np.percentile(smooth[smooth > 0.3 * smooth.max()], 60)
        pulse = float(np.count_nonzero(smooth > 0.5 * first)) / rate
        size = 2 ** max(6, round(np.log2(rate * min(max(pulse, 10e-6), 200e-6))))
        rows = iq.size // size
        spectra = (
            np.abs(fft.fft(iq[: rows * size].reshape(rows, size) * np.hanning(size), axis=1)) ** 2
        )
        quiet = np.median(spectra, axis=0)
        above = np.maximum(spectra - 1.5 * quiet, 0)
        strength = (above / (quiet + 1e-20)).sum(axis=1)
        loud = strength >= np.percentile(strength, 100 * (1 - min(0.5, 30 / rows)))
        profile = fft.fftshift(above[loud].mean(axis=0))
        profile = np.maximum(profile - 2 * np.median(profile), 0)
        total = np.cumsum(profile)
        step = rate / size
        a, b = np.searchsorted(total, [0.03 * total[-1], 0.97 * total[-1]])
        edge = context.centre_hz - rate / 2
        low, high = round(edge + (a - 0.5) * step), round(edge + (b + 0.5) * step)
        noise = float(np.mean(fft.fftshift(quiet)[a : b + 1])) / np.log(2)
        ratio = float(np.mean(fft.fftshift(spectra[loud].mean(axis=0))[a : b + 1])) / noise
        survey = subject.survey
        inside = slice(survey.index(low), survey.index(high) + 1)
        new = Candidate(
            id=-1,
            low_hz=low,
            high_hz=high,
            centre_hz=round((low + high) / 2),
            snr_db=10 * float(np.log10(max(ratio - 1, 1e-3))),
            peak_db=float(survey.max_db[inside].max()),
            duty=min(1.0, (stop - start) / context.seconds),
            spans=(Span(start, stop),),
        )
        return new, pulse


class RadioMicrophone:
    """Wide FM with sound and, from most makers, a pilot tone above hearing that opens the receiver."""

    name = "radio-mic"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("radio-mic",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "pilot": Fact("kHz", 30, 35),
        "deviation": Fact("kHz", 0, 200),
    }

    BANDS_HZ = ((173_700_000, 175_100_000), (470_000_000, 703_000_000), (863_000_000, 865_100_000))
    PILOTS_HZ = (32_000.0, 32_382.0, 32_768.0)
    PILOT_DB = 13.0
    PILOT_DEVIATION_HZ = (300.0, 8_000.0)

    def wants(self, candidate: Candidate) -> bool:
        inside = any(low <= candidate.centre_hz <= high for low, high in self.BANDS_HZ)
        return inside and 30_000 <= candidate.width_hz <= 250_000 and candidate.longest_s >= 0.3

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        rate = subject.rate_hz
        piece = max(subject.pieces, key=lambda s: s.stop - s.start, default=slice(0, 0))
        iq = subject.iq[piece][: round(1.0 * rate)]
        if rate < 80_000 or iq.size < 0.25 * rate:
            return
        level = np.abs(iq)
        wobble = float(level.var() - subject.noise_power / 2) / float(level.mean()) ** 2
        if wobble > 0.08:
            return
        sound = np.angle(iq[1:] * np.conj(iq[:-1])) * (rate / (2 * np.pi))
        sound = (sound - np.median(sound)).astype(np.float32)
        freqs, power = signal.welch(sound, rate, nperseg=round(rate / 25), scaling="spectrum")
        deviation = float(np.percentile(np.abs(sound), 99)) / 1000
        around = float(np.median(power[(freqs > 30_500) & (freqs < 34_500)]))
        for pilot in self.PILOTS_HZ:
            height = float(power[np.abs(freqs - pilot) < 60].max())
            margin = 10 * float(np.log10(height / around))
            strength = float(np.sqrt(2 * height))
            if (
                margin >= self.PILOT_DB
                and self.PILOT_DEVIATION_HZ[0] <= strength <= self.PILOT_DEVIATION_HZ[1]
            ):
                yield Evidence(
                    "radio-mic",
                    Certainty.MEASURED,
                    score_db(margin - self.PILOT_DB),
                    {"pilot": pilot / 1000, "deviation": round(deviation, 1)},
                )
                return
        low = float(power[(freqs > 50) & (freqs < 6_000)].sum())
        middle = float(power[(freqs > 6_000) & (freqs < 18_000)].sum())
        above = float(power[(freqs > 22_000) & (freqs < 35_000)].sum())
        if low > middle and low > 30 * above and 5 <= deviation <= 55:
            yield Evidence("radio-mic", Certainty.LIKELY, 0.0, {"deviation": round(deviation, 1)})


DETECTORS = (LongRangeRadar(), RadioMicrophone())
