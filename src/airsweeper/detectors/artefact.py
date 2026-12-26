"""Signals that the receiver makes itself: the centre spike, mirror images and overload."""

from __future__ import annotations

from collections.abc import Iterator, Mapping

import numpy as np

from airsweeper.channel import channel_rate
from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import Candidate, Certainty, Evidence, Fact, Span, score_db, shared_time

IMAGE_DB = 25.0
IMAGE_MATCH = 0.8  # fraction of the modulation's amplitude that matches coherently
CLIPPED = 1e-3
SPILL_DB = 30.0


def _conjugate_match(subject: SliceSubject, weak: Candidate, strong: Candidate) -> bool:
    span = max(weak.spans, key=lambda s: s.seconds, default=Span(0.0, 0.0))
    seconds = min(span.seconds, 0.1)
    if seconds < 0.01:
        return False
    start = span.start + (span.seconds - seconds) / 2
    centre, rate = subject.survey.centre_hz, subject.survey.rate_hz
    offset = abs(strong.centre_hz - centre)
    width = 1.2 * max(weak.width_hz, strong.width_hz)
    if width >= min(2 * offset, rate - 2 * offset):
        return False  # the two cuts must not overlap, including at the slice edges
    output_rate = channel_rate(width, rate)
    # Use exact opposite offsets so an error in the candidate centres cannot
    # make a true conjugate copy rotate relative to its original.
    mirror = 2 * centre - strong.centre_hz
    original = subject.tune(strong.centre_hz, width, start, seconds, output_rate)
    reflected = subject.tune(mirror, width, start, seconds, output_rate).conj()
    pad = max(1, round(0.001 * output_rate))  # leave out filter transients
    original, reflected = original[pad:-pad], reflected[pad:-pad]
    # Two unmodulated carriers can match by frequency alone. Cancel a steady
    # tone at the original's frequency and compare the remaining modulation.
    step = np.vdot(original[:-1], original[1:])
    turn = step / abs(step) if step else np.complex64(1)
    original = original[1:] - turn * original[:-1]
    reflected = reflected[1:] - turn * reflected[:-1]
    scale = float(np.linalg.norm(original)) * float(np.linalg.norm(reflected))
    return scale > 0 and abs(np.vdot(original, reflected)) >= IMAGE_MATCH * scale


class Artefacts:
    name = "artefacts"
    version = 2
    scope = "slice"
    types = ("centre-spike", "image", "overload", "spill")
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "below": Fact("dB", 0, 200),
        "clipped": Fact("", 0, 1),
    }

    def wants(self, candidate: Candidate) -> bool:
        return True

    def examine(self, subject: SliceSubject, context: Context) -> Iterator[Evidence]:
        survey = subject.survey
        centre = survey.centre_hz
        bin_hz = survey.bin_hz
        for c in subject.candidates:
            near = abs(c.centre_hz - centre) <= 2 * bin_hz
            if near and c.duty > 0.9 and c.width_hz <= 7 * bin_hz:
                yield Evidence("centre-spike", Certainty.MEASURED, 1.0, {}, c)
                continue
            yield from self._image(c, subject, centre)
            yield from self._spill(c, subject.candidates)
        if survey.clip > CLIPPED:
            half = survey.usable_hz // 2
            whole = Candidate(
                id=-1,
                low_hz=centre - half,
                high_hz=centre + half,
                centre_hz=centre,
                snr_db=0.0,
                peak_db=0.0,
                duty=1.0,
                spans=(Span(0.0, survey.seconds),),
            )
            score = score_db(10 * float(np.log10(survey.clip / CLIPPED)))
            facts = {"clipped": survey.clip}
            yield Evidence("overload", Certainty.MEASURED, score, facts, whole)

    def _image(self, c: Candidate, subject: SliceSubject, centre: int) -> Iterator[Evidence]:
        mirror = 2 * centre - c.centre_hz
        slack = max(1500.0, 0.1 * c.width_hz)
        for other in subject.candidates:
            if abs(other.centre_hz - mirror) > slack or other.id == c.id:
                continue
            below = other.peak_db - c.peak_db
            similar = max(c.width_hz, other.width_hz) <= 2 * min(c.width_hz, other.width_hz)
            if below < IMAGE_DB or not similar:
                continue
            certain = _conjugate_match(subject, c, other)
            yield Evidence(
                "image",
                Certainty.MEASURED if certain else Certainty.LIKELY,
                score_db(below - IMAGE_DB),
                {"below": round(below, 1)},
                c,
            )

    def _spill(self, c: Candidate, others: tuple[Candidate, ...]) -> Iterator[Evidence]:
        """Next to a very strong signal there is always some of its own power."""
        for other in others:
            gap = abs(other.centre_hz - c.centre_hz) - (other.width_hz + c.width_hz) / 2
            below = other.peak_db - c.peak_db
            if below < SPILL_DB or gap > 2 * other.width_hz or c.width_hz > 6 * other.width_hz:
                continue
            if shared_time(c.spans, other.spans) > 0.9:
                facts = {"below": round(below, 1)}
                yield Evidence("spill", Certainty.LIKELY, 0.0, facts, c)
                return


DETECTORS = (Artefacts(),)
