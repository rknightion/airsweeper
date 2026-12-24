"""Local interference: combs of lines, pulses across the whole slice, and carriers with nothing on them.

Idle 100BASE-TX follows ANSI X3.263 and IEEE 802.3 clause 25. No standard describes the other
sources. The rules come from watching what real interference has in common.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from functools import cache

import numpy as np
from numpy.typing import NDArray
from scipy import fft, stats

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import Candidate, Certainty, Evidence, Fact, score_count, score_db

SPACING_HZ = (20_000, 320_000)
TEETH = 8
TOOTH_SLACK_HZ = 4000
RASTERS_HZ = (6250, 12_500, 25_000, 50_000, 100_000, 200_000)
RASTER_SLACK_HZ = 125


def _comb(low: list[Candidate]) -> Candidate:
    centres = tuple(c.centre_hz for c in low)
    return Candidate(
        id=-1,
        low_hz=min(c.low_hz for c in low),
        high_hz=max(c.high_hz for c in low),
        centre_hz=(centres[0] + centres[-1]) // 2,
        snr_db=max(c.snr_db for c in low),
        peak_db=max(c.peak_db for c in low),
        duty=max(c.duty for c in low),
        spans=max(low, key=lambda c: c.duty).spans,
        origin="detector",
        teeth=centres,
    )


# ANSI X3.263 (TP-PMD), referenced by IEEE 802.3 clause 25. Idle is
# scrambled ones. The scrambler repeats after 2047 bits and MLT-3
# returns to its starting level after four such periods.
IDLE_HZ = 125_000_000 / (4 * 2047)


@cache
def _idle_power() -> NDArray[np.float64]:
    register = 0x7FF
    advances = []
    for _ in range(2047):
        bit = ((register >> 10) ^ (register >> 8)) & 1
        advances.append(1 - bit)
        register = (register << 1 | bit) & 0x7FF
    levels = np.array([0.0, 1.0, 0.0, -1.0])[np.cumsum(advances * 4) % 4]
    return np.abs(np.fft.fft(levels)[1::2]) ** 2


def _idle_match(subject: SliceSubject) -> tuple[float, float] | None:
    """Match the relative powers of both interleaved families of odd harmonics."""
    survey = subject.survey
    if survey.rate_hz < 4_000_000 or survey.seconds < 0.02:
        return None
    step = 2 * IDLE_HZ
    bins = survey.bin_hz
    count = int(survey.usable_hz / step) - 2
    if count < 90:
        return None
    grid = (np.arange(count) - count // 2) * step
    phases = np.arange(0, step, bins / 2)
    hz = grid[None, :] + phases[:, None]
    at = np.rint(hz / bins).astype(int) + survey.freqs.size // 2
    power = 10.0 ** ((survey.mean_db.astype(float) - survey.floor_db) / 10)
    lines = power[at - 1] + power[at] + power[at + 1] - 3
    lines[np.abs(hz) < 3 * bins] = 0
    # One strong station or the receiver's centre spike cannot set the alignment.
    scores = np.median(lines, axis=1)
    best = int(np.argmax(scores))
    middle = np.median(scores)
    if scores[best] < middle + max(0.2, 7 * np.median(np.abs(scores - middle))):
        return None
    values = lines[best]
    values = np.minimum(values, np.quantile(values, 0.98))
    values -= values.mean()
    # The receiver can be tuned anywhere. Compare every cyclic shift without
    # constructing a matrix of thousands of copies of the spectrum.
    pattern = _idle_power()
    full = np.resize(pattern, pattern.size + count - 1)
    total = np.concatenate(([0.0], np.cumsum(full)))
    squares = np.concatenate(([0.0], np.cumsum(full**2)))
    spread = squares[count:] - squares[:-count] - (total[count:] - total[:-count]) ** 2 / count
    norms = np.linalg.norm(values) * np.sqrt(np.maximum(spread, 0))
    corr = np.correlate(full, values, "valid") / np.maximum(norms, 1e-20)
    score = float(corr.max())
    if score < max(0.75, 4.6 / np.sqrt(count / 2)):
        return None
    return score, float(phases[best])


class SteadyComb:
    name = "steady-comb"
    version = 3
    scope = "slice"
    types = ("comb-steady", "ethernet-100tx")
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "correlation": Fact("", 0, 1),
        "spacing": Fact("Hz", *SPACING_HZ),
        "teeth": Fact("", TEETH, 1000),
    }

    def wants(self, candidate: Candidate) -> bool:
        return candidate.width_hz < 60_000

    def examine(self, subject: SliceSubject, context: Context) -> Iterator[Evidence]:
        everything = sorted(subject.candidates, key=lambda c: c.centre_hz)
        left = [c for c in everything if c.duty > 0.85]
        if len(left) >= TEETH and (idle := _idle_match(subject)):
            score, phase = idle
            step = 2 * IDLE_HZ
            teeth = [
                c
                for c in left
                if abs((c.centre_hz - context.centre_hz - phase + step / 2) % step - step / 2)
                <= TOOTH_SLACK_HZ
            ]
            if len(teeth) >= TEETH:
                teeth = self._weak_teeth(
                    everything, teeth, step, context.centre_hz + phase, TOOTH_SLACK_HZ
                )
                facts = {
                    "spacing": round(4 * IDLE_HZ, 1),
                    "teeth": len(teeth),
                    "correlation": round(score, 3),
                }
                for target in (_comb(teeth), *teeth):
                    yield Evidence("ethernet-100tx", Certainty.MEASURED, score, facts, target)
                taken = {c.id for c in teeth}
                left = [c for c in left if c.id not in taken]
        width = 2 * subject.survey.usable_hz / 2
        while len(left) >= TEETH:
            found = self._best(left, width)
            if not found:
                return
            teeth, spacing = found
            slack = min(TOOTH_SLACK_HZ, 0.04 * spacing)
            teeth = self._weak_teeth(everything, teeth, spacing, teeth[0].centre_hz, slack)
            facts = {"spacing": round(spacing, 1), "teeth": len(teeth)}
            score = score_count(len(teeth), TEETH)
            comb = _comb(teeth)
            for target in (comb, *teeth):
                yield Evidence("comb-steady", Certainty.MEASURED, score, facts, target)
            taken = {c.id for c in teeth}
            left = [c for c in left if c.id not in taken]

    def _weak_teeth(
        self,
        items: list[Candidate],
        teeth: list[Candidate],
        spacing: float,
        first: float,
        slack: float,
    ) -> list[Candidate]:
        """Add lines that sit on the comb but were too weak or broken to help find it."""
        limit = max(t.snr_db for t in teeth) + 3
        chosen = {c.id for c in teeth}
        for c in items:
            away = (c.centre_hz - first + spacing / 2) % spacing - spacing / 2
            if abs(away) <= slack and c.snr_db < limit:
                chosen.add(c.id)
        return [c for c in items if c.id in chosen]

    def _best(self, items: list[Candidate], width: float) -> tuple[list[Candidate], float] | None:
        centres = np.array([c.centre_hz for c in items], float)
        # the chance that some line lies near any given place, if lines were scattered at random
        chance = 1 - np.exp(-centres.size / width * 2 * TOOTH_SLACK_HZ)
        best: tuple[int, list[int], float] | None = None
        trials = max(1, centres.size * 8)
        for i in range(centres.size):
            for j in range(i + 1, min(centres.size, i + 9)):
                spacing = centres[j] - centres[i]
                if not SPACING_HZ[0] <= spacing <= SPACING_HZ[1]:
                    continue
                hits, steps, exact = self._walk(centres, i, spacing)
                if len(hits) < TEETH or (best and len(hits) <= best[0]):
                    continue
                if any(
                    abs(exact - r * round(exact / r)) < RASTER_SLACK_HZ and exact / r < 2.5
                    for r in RASTERS_HZ
                ):
                    continue
                if stats.binom.sf(len(hits) - 3, max(1, steps - 1), chance) * trials > 1e-3:
                    continue
                best = (len(hits), hits, exact)
        return ([items[k] for k in best[1]], best[2]) if best else None

    def _walk(
        self, centres: NDArray[np.float64], start: int, spacing: float
    ) -> tuple[list[int], int, float]:
        """Follow a comb upwards from one line, correcting the spacing as teeth are found."""
        hits, numbers, step, missed = [start], [0], spacing, 0
        k = 0
        slack = min(TOOTH_SLACK_HZ, 0.1 * spacing)
        while missed < 2:
            k += 1
            expected = centres[start] + k * step
            if expected > centres[-1] + slack:
                break
            near = int(np.argmin(np.abs(centres - expected)))
            if abs(centres[near] - expected) <= slack and near != hits[-1]:
                hits.append(near)
                numbers.append(k)
                missed = 0
                step = (centres[near] - centres[start]) / k
            else:
                missed += 1
        return hits, numbers[-1] + 1, step


class PulsedComb:
    name = "pulsed-comb"
    version = 1
    scope = "slice"
    types = ("comb-pulsed",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "teeth": Fact("", TEETH, 10_000),
        "burst": Fact("s", 0, 100),
        "bursts": Fact("", 3, 1e6),
    }

    def wants(self, candidate: Candidate) -> bool:
        return candidate.width_hz < 500_000 and len(candidate.spans) >= 3 and candidate.duty < 0.8

    def examine(self, subject: SliceSubject, context: Context) -> Iterator[Evidence]:
        items = list(subject.candidates)
        if len(items) < TEETH:
            return
        step = 0.01
        cells = max(1, int(context.seconds / step) + 1)
        on = np.zeros((len(items), cells), np.float32)
        for row, c in enumerate(items):
            for span in c.spans:
                on[row, int(span.start / step) : int(span.stop / step) + 1] = 1
        centred = on - on.mean(axis=1, keepdims=True)
        length = np.linalg.norm(centred, axis=1, keepdims=True)
        centred /= np.maximum(length, 1e-6)
        alike = centred @ centred.T > 0.8
        left = set(range(len(items)))
        while left:
            seed = max(left, key=lambda i: sum(alike[i, j] for j in left))
            members = sorted((j for j in left if alike[seed, j]), key=lambda j: items[j].centre_hz)
            left -= set(members) | {seed}
            if len(members) < TEETH:
                return
            teeth = [items[j] for j in members]
            if teeth[-1].centre_hz - teeth[0].centre_hz < 1_000_000:
                continue
            spans = teeth[0].spans
            facts = {
                "teeth": len(teeth),
                "bursts": len(spans),
                "burst": round(float(np.median([s.seconds for s in spans])), 4),
            }
            score = score_count(len(teeth), TEETH)
            for target in (_comb(teeth), *teeth):
                yield Evidence("comb-pulsed", Certainty.MEASURED, score, facts, target)


class Pulses:
    name = "pulses"
    version = 1
    scope = "slice"
    types = ("pulses",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"pulses": Fact("", 1, 1e6), "rate": Fact("/s", 0, 1000)}

    def wants(self, candidate: Candidate) -> bool:
        return candidate.longest_s < 0.012 and candidate.width_hz > 500_000

    def examine(self, subject: SliceSubject, context: Context) -> Iterator[Evidence]:
        for c in subject.candidates:
            share = c.width_hz / subject.survey.usable_hz
            if share < 0.6 or len(c.spans) < 3:
                continue
            facts = {"pulses": len(c.spans), "rate": round(len(c.spans) / context.seconds, 2)}
            yield Evidence("pulses", Certainty.MEASURED, score_count(len(c.spans), 3), facts, c)


class Carrier:
    """A line with no modulation for at least a second. Any measured signal type beats it; see naming.py."""

    name = "carrier"
    version = 1
    scope = "channel"
    types = ("carrier",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"steadiness": Fact("Hz", 0, 1e4)}

    def wants(self, candidate: Candidate) -> bool:
        return candidate.longest_s >= 1.2 and candidate.width_hz < 12_000

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        rate = subject.rate_hz
        size = rate  # one second
        whole = subject.iq if subject.candidate.duty > 0.85 else self._longest(subject)
        if whole.size < size:
            return
        starts = np.linspace(0, whole.size - size, min(4, whole.size // size)).astype(int)
        noise = subject.noise_power
        extra, tones, lines, snrs = [], [], [], []
        for start in starts:
            iq = whole[start : start + size]
            spectrum = fft.fftshift(np.abs(fft.fft(iq * np.hanning(size))) ** 2)
            spectrum *= 1.0 / (np.sum(np.hanning(size) ** 2) * size)  # sums to the mean power
            top = int(np.argmax(spectrum))
            line = float(spectrum[max(0, top - 10) : top + 11].sum())
            rest = float(spectrum.sum()) - line
            extra.append((rest - noise) / line)  # power beside the line that noise does not explain
            snrs.append(line / noise)
            lines.append(top - size // 2)
            # a tone or data on the carrier shows as a line in the envelope
            envelope = np.abs(iq)
            wobble = np.abs(fft.rfft((envelope / envelope.mean() - 1) * np.hanning(size)))
            tones.append(20 * np.log10(wobble[8:].max() / (size / 4) + 1e-12))
        snr_db = 10 * float(np.log10(min(snrs)))
        doubt = 0.12 / min(snrs)  # the noise level is only known to about 12%
        if snr_db < -7 or max(extra) > 0.02 + 1.5 * doubt:
            return
        noise_tone = -snr_db - 10 * np.log10(size) + 21  # about the strongest line that noise makes
        if max(tones) > max(-30.0, noise_tone):
            return
        sure = max(extra) + doubt < 0.05 and noise_tone < -20
        yield Evidence(
            "carrier",
            Certainty.MEASURED if sure else Certainty.LIKELY,
            score_db(snr_db - 4),
            {"steadiness": float(np.ptp(lines))},
        )

    def _longest(self, subject: Channel) -> NDArray[np.complex64]:
        """The longest time on air without a break, less a little at each end."""
        edges = np.flatnonzero(np.diff(np.concatenate([[0], subject.active.astype(np.int8), [0]])))
        start, stop = max(edges.reshape(-1, 2).tolist(), key=lambda e: e[1] - e[0], default=(0, 0))
        trim = subject.rate_hz // 50
        return subject.iq[start + trim : max(start + trim, stop - trim)]


DETECTORS = (SteadyComb(), PulsedComb(), Pulses(), Carrier())
