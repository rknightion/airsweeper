"""Mode S and ADS-B on 1090 MHz, from ICAO Annex 10 volume IV, 3.1.2.

A frame lasts 64 or 120 microseconds and is wider than any channel, so this looks at raw samples,
and only when 1090 MHz is inside the recording. A frame counts when its 24-bit checksum leaves
nothing: that is so for extended squitters (downlink formats 17 and 18) and for all-call replies
(format 11) to interrogator zero.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from fractions import Fraction
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage, signal

from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import Candidate, Certainty, Evidence, Fact, Span, score_count

CENTRE_HZ = 1_090_000_000
WIDTH_HZ = 2_000_000
RATE = 10_000_000  # five samples to half a microsecond
CHIP = 5
PULSES = (0, 2, 7, 9)  # the preamble, in half microseconds
QUIET = (1, 3, 4, 5, 6, 8, 10, 11, 12, 13, 14, 15)
FRAMES_NEEDED = 3


def _remainders() -> NDArray[np.uint8]:
    """What each bit of a long frame adds to the checksum. A short one uses the last 56 rows."""
    rows = np.empty((112, 24), np.uint8)
    value = 1
    for row in range(111, -1, -1):
        rows[row] = [(value >> (23 - i)) & 1 for i in range(24)]
        value <<= 1
        if value >> 24:
            value ^= 0x1FFF409
    return rows


REMAINDERS = _remainders()
PLACES = 1 << np.arange(23, -1, -1)


class ModeS:
    name = "modes"
    version = 1
    scope: Literal["slice"] = "slice"
    types = ("mode-s", "ads-b")
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "frames": Fact(low=0, high=1_000_000),
        "strongest": Fact(unit="dBFS", low=-150, high=10),
        "long_share": Fact(unit="%", low=0, high=100),
    }

    CHUNK = 0.25
    SECONDS = 3.0
    MOST_SAMPLES = 20_000_000

    def wants(self, candidate: Candidate) -> bool:
        return False  # the frames are too short to be candidates

    def examine(self, subject: SliceSubject, context: Context) -> Iterable[Evidence]:
        survey = subject.survey
        part = survey.freqs[survey.usable]
        if not part[0] + 0.7e6 <= CENTRE_HZ <= part[-1] - 0.7e6:
            return
        noise = survey.noise_density(CENTRE_HZ - 8e5, CENTRE_HZ + 8e5)
        budget = min(self.SECONDS, self.MOST_SAMPLES / survey.rate_hz, survey.seconds)
        chunks = max(1, int(budget / self.CHUNK))
        frames, on = [], 0.0
        for index, start in enumerate(
            np.linspace(0, max(0.0, survey.seconds - self.CHUNK), chunks).tolist()
        ):
            iq, width = self._on_air(subject, start, noise)
            on += iq.size / survey.rate_hz
            if iq.size > 100:
                frames.append(_frames(iq, survey.rate_hz, index * RATE))
        if not frames:
            return
        start, kind, rest, address, power = (np.concatenate(c) for c in zip(*frames, strict=True))
        squitter = _once(start, (rest == 0) & ((kind == 17) | (kind == 18)))
        call = _once(start, (rest == 0) & (kind == 11))
        # other replies hide the address in the checksum: they count when it is one already proved
        known = np.unique(address[squitter | call])
        answers = np.isin(kind, (0, 4, 5, 16, 20, 21)) & (rest != 0) & np.isin(rest, known)
        good = _once(start, squitter | call | answers)
        proved = int(np.count_nonzero(squitter | call))
        if proved < FRAMES_NEEDED:
            return
        strongest = float(power[good].max())
        low, high = CENTRE_HZ - WIDTH_HZ // 2, CENTRE_HZ + WIDTH_HZ // 2
        candidate = Candidate(
            id=-1,
            low_hz=low,
            high_hz=high,
            centre_hz=CENTRE_HZ,
            snr_db=10 * float(np.log10(max(float(np.median(power[good])) / (noise * width), 1e-3))),
            peak_db=float(survey.max_db[survey.index(low) : survey.index(high) + 1].max()),
            duty=min(1.0, on / (chunks * self.CHUNK)),
            spans=(Span(0.0, survey.seconds),),
            origin="detector",
        )
        facts = {
            "frames": int(np.count_nonzero(good)),
            "strongest": round(10 * float(np.log10(strongest)), 1),
            "long_share": round(100 * float(np.mean(kind[good] >= 16)), 1),
        }
        # noise passes one 24-bit checksum in a recording less than once in a thousand, three never
        count = int(np.count_nonzero(squitter))
        if count >= FRAMES_NEEDED:
            yield Evidence(
                "ads-b",
                Certainty.DECODED,
                score_count(count, FRAMES_NEEDED),
                {**facts, "carries": "position"},
                candidate,
                covers=(low, high),
            )
        yield Evidence(
            "mode-s",
            Certainty.DECODED,
            score_count(proved, FRAMES_NEEDED),
            {**facts, "carries": "data"},
            candidate,
            covers=(low, high),
        )

    def _on_air(
        self, subject: SliceSubject, start: float, noise: float
    ) -> tuple[NDArray[np.complex64], float]:
        """Samples around 1090 MHz, joined, of the times with more than noise, and their width."""
        rate = subject.survey.rate_hz
        iq = subject.read(start, self.CHUNK)
        width = float(rate)
        if rate > 3_200_000:
            offset = (CENTRE_HZ - subject.survey.centre_hz) / rate
            turn = np.exp(-2j * np.pi * (offset * np.arange(iq.size) % 1.0)).astype(np.complex64)
            taps = signal.firwin(31, 1.4e6, fs=rate).astype(np.float32)
            iq = signal.oaconvolve(iq * turn, taps, mode="same").astype(np.complex64)
            width = rate * float(np.sum(taps**2))
        power = ndimage.uniform_filter1d(np.abs(iq) ** 2, round(50e-6 * rate))
        busy = ndimage.maximum_filter1d(power > 1.7 * noise * width, round(80e-6 * rate) | 1)
        return iq[busy], width


def _once(start: NDArray, good: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """The same choice with one left of any that overlap: a frame is tried at several places."""
    out = np.zeros(good.size, bool)
    last = -(10**9)
    for index in np.flatnonzero(good).tolist():
        if start[index] - last > 60 * 2 * CHIP:
            out[index] = True
            last = start[index]
    return out


def _frames(iq: NDArray[np.complex64], rate_hz: int, origin: int) -> tuple[NDArray, ...]:
    """Place, format, checksum remainder, address field and pulse power of all that looks like a
    frame.
    """
    ratio = Fraction(RATE, rate_hz)
    fine = signal.resample_poly(iq, ratio.numerator, ratio.denominator)
    running = np.concatenate([[0.0], np.cumsum(np.abs(fine) ** 2, dtype=np.float64)])
    chip = (running[CHIP:] - running[:-CHIP]) / CHIP
    count = max(0, chip.size - 240 * CHIP)
    pulse = np.sum([chip[p * CHIP : p * CHIP + count] for p in PULSES], axis=0) / len(PULSES)
    quiet = np.sum([chip[p * CHIP : p * CHIP + count] for p in QUIET], axis=0) / len(QUIET)
    contrast = pulse - quiet
    likely = pulse > 2 * quiet
    if count:
        likely &= contrast >= ndimage.maximum_filter1d(contrast, 5)
    # the best place for the preamble may be a sample away from the best place for the data
    starts = np.flatnonzero(ndimage.binary_dilation(likely, iterations=1)) if count else likely
    starts = starts.astype(np.int64)
    first = starts[:, None] + CHIP * (16 + 2 * np.arange(112))
    bits = (chip[first] > chip[first + CHIP]).astype(np.int64)
    kind = bits[:, :5] @ np.array([16, 8, 4, 2, 1])
    long = bits @ REMAINDERS % 2 @ PLACES
    short = bits[:, :56] @ REMAINDERS[56:] % 2 @ PLACES
    rest = np.where(kind >= 16, long, short)
    return origin + starts, kind, rest, bits[:, 8:32] @ PLACES, pulse[starts]


DETECTORS = (ModeS(),)
