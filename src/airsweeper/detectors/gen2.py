"""GS1 EPC Gen2 v2.1 reader measurements (Figure 6-4, Table 6-32 and Annex F)."""

from collections.abc import Iterator
from typing import ClassVar, Literal

import numpy as np
from numpy.typing import NDArray
from scipy.ndimage import binary_closing, binary_opening, maximum_filter1d, uniform_filter1d

from airsweeper import gen2
from airsweeper.candidates import merge_spans
from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import Candidate, Certainty, Evidence, Fact, Span, score_count

_RATE = 2_000_000
_PASSBAND_HZ = 650_000
_MIN_QUERIES = 2
# Figure 6-4 and Table 6-32 bound a Query to under 1.5 ms, even at 25 us Tari.
_SEPARATION_S = 0.0015


def _sliced_envelope(iq: NDArray[np.complex64]) -> NDArray[np.float32]:
    """Use the local CW level, not the highest noisy sample, to slice the envelope."""
    envelope = uniform_filter1d(np.abs(iq), 3)
    cw = maximum_filter1d(uniform_filter1d(envelope, 32), 256)
    pair = np.ones(2, bool)
    high = binary_opening(envelope > 0.52 * cw, structure=pair)
    return binary_closing(high, structure=pair).astype(np.float32)


def _calibrated(iq: NDArray[np.complex64], start: int) -> tuple[float, float] | None:
    """Confirm three calibration intervals and pulse widths; return Tari and carrier offset."""
    # Re-measure around the checked preamble with a local, robust high level rather
    # than the peak envelope used by the offline reader to find potential frames.
    lead = 32
    if start < lead:
        return None
    local = iq[start - lead : start + 700]
    envelope = uniform_filter1d(np.abs(local), 2)
    edges = np.diff((envelope > 0.5 * np.percentile(envelope, 80)).astype(np.int8))
    falls = np.flatnonzero(edges == -1) + 1
    first = int(np.searchsorted(falls, lead - 3))
    if first + 4 > falls.size or falls[first] > lead + 3:
        return None
    falls = falls[first : first + 4]
    rises = np.flatnonzero(edges == 1) + 1
    rises = rises[np.searchsorted(rises, falls[0]) :][:4]
    if rises.size != 4 or np.any(rises[:3] >= falls[1:]):
        return None
    delimiter, *widths = (rises - falls) / 2
    tari, rtcal, trcal = np.diff(rises) / 2
    # Allow for sample quantisation, channel filtering and noise, not extra symbols.
    if not (
        11.875 - 1.0 <= delimiter <= 13.125 + 1.0
        and 6.25 - 0.75 <= tari <= 25.0 + 0.75
        and 2.5 * tari - 1.5 <= rtcal <= 3.0 * tari + 1.5
        and 1.1 * rtcal - 1.5 <= trcal <= 3.0 * rtcal + 1.5
        and min(widths) >= max(2.0, 0.265 * tari) - 1.0
        and max(widths) <= 0.525 * tari + 1.0
    ):
        return None
    # Use the carrier just before the delimiter to avoid giving a nearby candidate
    # the name merely because its widened cut can hear the same Query.
    cw = local[: falls[0] - 3]
    offset = float(np.angle(np.vdot(cw[:-3], cw[3:])) * (_RATE / (6 * np.pi)))
    return float(tari), offset


class Gen2:
    name = "rfid-gen2"
    version = 1
    scope: Literal["slice"] = "slice"
    types = ("rfid-uhf",)
    needs: tuple[str, ...] = ()
    facts: ClassVar = {"queries": Fact("", _MIN_QUERIES), "tari_us": Fact("µs", 5.5, 25.75)}

    def wants(self, candidate: Candidate) -> bool:
        return (
            not candidate.teeth
            and candidate.width_hz <= 500_000
            and candidate.longest_s >= _SEPARATION_S
            and candidate.snr_db >= 6.0
        )

    def examine(self, subject: SliceSubject, context: Context) -> Iterator[Evidence]:
        if context.rate_hz < _RATE:
            return
        # The candidate can be mostly CW. The ordinary channel cut may throw away
        # the modulation sidebands. Read bounded stretches from the original slice.
        named_carriers: list[float] = []
        slack = max(4_000, 2 * subject.survey.bin_hz)
        for candidate in sorted(subject.candidates, key=lambda c: -c.snr_db)[:12]:
            hits: list[tuple[float, float]] = []
            windows = merge_spans(
                [
                    Span(max(0.0, span.start - _SEPARATION_S), span.stop + _SEPARATION_S)
                    for span in candidate.spans
                ],
                0.0,
            )
            for window in sorted(windows, key=lambda span: -span.seconds)[:4]:
                iq = subject.tune(
                    candidate.centre_hz,
                    _PASSBAND_HZ,
                    window.start,
                    min(0.12, window.seconds),
                    _RATE,
                )
                previous = -round(_RATE * _SEPARATION_S)
                for at, _ in gen2.queries(_sliced_envelope(iq), _RATE):
                    if at - previous < _RATE * _SEPARATION_S:
                        continue
                    if (checked := _calibrated(iq, at)) is None:
                        continue
                    tari, offset = checked
                    carrier = candidate.centre_hz + offset
                    if candidate.low_hz - slack <= carrier <= candidate.high_hz + slack:
                        hits.append((carrier, tari))
                        previous = at
                if len(hits) >= _MIN_QUERIES:
                    carrier, _ = np.median(hits, axis=0)
                    matched = [tari for hz, tari in hits if abs(hz - carrier) <= slack]
                    if len(matched) < _MIN_QUERIES:
                        continue
                    if all(abs(hz - carrier) > slack for hz in named_carriers):
                        named_carriers.append(float(carrier))
                        yield Evidence(
                            "rfid-uhf",
                            Certainty.MEASURED,
                            score_count(len(matched), _MIN_QUERIES),
                            {"queries": len(matched), "tari_us": float(np.median(matched))},
                            candidate,
                        )
                    break


DETECTORS = (Gen2(),)
