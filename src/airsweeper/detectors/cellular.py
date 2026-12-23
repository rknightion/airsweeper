"""GSM, GSM-R, LTE and NR base stations.

Standards: 3GPP TS 45.002 (GSM bursts, frames and training sequences), 45.004 (GMSK) and 45.010
(slot lengths); TS 36.211 (LTE); TS 38.211 and 38.213 (NR).

GSM: the beacon carrier of a cell sends a pure tone 67.7 kHz above its centre in frames 0, 10, 20,
30 and 40 of every 51, and a burst with a long known sequence one frame after each. Other carriers
show GMSK at 270.833 kbit/s with one of eight training sequences in the middle of each slot. GSM-R
is the same system in a band of its own.

LTE and NR: the cyclic prefix finds the signal and gives the symbol timing. Then the primary
synchronisation signal names it. LTE and NR at 15 kHz spacing have the same prefix, so without that
signal the type stays "ofdm".
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.detectors.ofdm import (
    CELL_RATE,
    CONTRAST,
    FACTS,
    LOOK_S,
    SHORTEST_S,
    Piece,
    Prefix,
    Samples,
    attach,
    bands,
    cellular_prefix,
    extent,
    look_at,
    patch,
    seen,
    slot_symbols,
)
from airsweeper.model import (
    Candidate,
    Certainty,
    Evidence,
    Fact,
    FactValue,
    score_count,
    score_db,
)

# GSM ---------------------------------------------------------------------------------------------

BIT_HZ = 13e6 / 48
TONE_HZ = BIT_HZ / 4
FRAME_S = 1250 / BIT_HZ
SLOT_S = 156.25 / BIT_HZ
MULTIFRAME_S = 51 * FRAME_S
RATE = 2 * BIT_HZ
RAILWAY_HZ = (918_000_000, 925_000_000)

TRAINING = (  # table 5.2.3a
    "00100101110000100010010111",
    "00101101110111100010110111",
    "01000011101110100100001110",
    "01000111101101000100011110",
    "00011010111001000001101011",
    "01001110101100000100111010",
    "10100111110110001010011111",
    "11101111000100101110111100",
)
SYNC = "1011100101100010000001000000111100101101010001010111011000011011"  # table 5.2.5-3


@cache
def _template(bits: str) -> Samples:
    """GMSK of known bits at two samples a bit, without the first and last, which depend on
    others."""
    over = 16
    changed = np.array([a == b for a, b in itertools.pairwise(bits)])
    pulse = np.repeat(changed * 2.0 - 1.0, over)
    sigma = np.sqrt(np.log(2)) / (2 * np.pi * 0.3) * over
    smooth = ndimage.gaussian_filter1d(pulse, sigma, mode="nearest")
    phase = np.cumsum(smooth) * np.pi / 2 / over
    out = np.exp(1j * phase[over + over // 4 : -over : over // 2]).astype(np.complex64)
    return out / np.float32(np.sqrt(out.size))


def _alike(x: Samples, known: Samples) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
    """Power of x that agrees with a known piece, and all its power, for each starting sample."""
    size = fft.next_fast_len(x.size + known.size)
    spectrum = fft.fft(x, size) * np.conj(fft.fft(known, size))
    match = np.abs(fft.ifft(spectrum)[: x.size - known.size]) ** 2
    run = np.concatenate([[0], np.cumsum(np.abs(x).astype(np.float64) ** 2)])
    return match.astype(np.float32), (run[known.size : -1] - run[: -known.size - 1]).astype(
        np.float32
    )


def _to_two_a_bit(x: Samples, rate_hz: float, centre_hz: float) -> Samples:
    """Move centre_hz to 0, keep 270 kHz around it, at two samples a bit."""
    size = fft.next_fast_len(x.size)
    spectrum = fft.fft(x, size)
    count = round(RATE * size / rate_hz)
    offsets = np.rint(np.fft.fftfreq(count, 1 / count)).astype(np.int64)
    middle = round(centre_hz * size / rate_hz)
    near = np.abs(offsets) < 140_000 * size / rate_hz
    part = np.where(
        near & (np.abs(offsets + middle) < size // 2), spectrum[(offsets + middle) % size], 0
    )
    left = centre_hz - middle * rate_hz / size
    out = fft.ifft(part) * (count / size)
    return (out * np.exp(-2j * np.pi * left / RATE * np.arange(count))).astype(np.complex64)


@dataclass(frozen=True, slots=True)
class Tones:
    hz: float
    times: NDArray[np.float64]  # middle of each tone
    share: float


def find_tones(x: Samples, rate_hz: float) -> Tones | None:
    """Moments of 0.4 ms when nearly all power near a frequency sits in one line."""
    size, hop = round(384e-6 * rate_hz), round(128e-6 * rate_hz)
    rows = (x.size - size) // hop + 1
    if rows < 32:
        return None
    parts = np.lib.stride_tricks.sliding_window_view(x, size)[::hop]
    power = np.abs(fft.fft(parts, axis=1)) ** 2
    step = rate_hz / size
    line = power + np.roll(power, 1, axis=1) + np.roll(power, -1, axis=1)
    reach = round(100_000 / step)
    # the carrier lies 67.7 kHz below the tone
    around = ndimage.uniform_filter1d(power, 2 * reach + 1, axis=1, mode="wrap") * (2 * reach + 1)
    around = np.roll(around, round(TONE_HZ / step), axis=1)
    loud = around > 0.3 * np.percentile(around.max(axis=1), 90)
    share = np.where(loud, line / np.maximum(around, 1e-30), 0)
    best = np.argmax(share, axis=1)
    top = share[np.arange(rows), best]
    hit = (top > 0.6) & (top < 1.6)
    if not 3 <= hit.sum() < 0.15 * rows:
        return None
    # one carrier has all its tones on one frequency
    common = int(np.argmax(np.convolve(np.bincount(best[hit], minlength=size), [1, 1, 1], "same")))
    hit &= np.abs((best - common + size // 2) % size - size // 2) <= 1
    index = np.flatnonzero(hit)
    if index.size < 3:
        return None
    groups = np.split(index, np.flatnonzero(np.diff(index) > 2) + 1)
    times, turns = [], 0j
    base = common * step if common < size / 2 else common * step - rate_hz
    mix = np.exp(-2j * np.pi * base / rate_hz * np.arange(size))
    half = size // 2
    for group in groups:
        times.append((float(np.average(group, weights=top[group])) * hop + size / 2) / rate_hz)
        for row in group:
            y = parts[row] * mix
            turns += complex(np.vdot(y[:half].sum(), y[half : 2 * half].sum()))
    hz = base + float(np.angle(turns)) / (2 * np.pi * half / rate_hz)
    return Tones(hz, np.array(times), float(top[index].mean()))


def match_multiframe(times: NDArray[np.float64], seconds: float) -> NDArray[np.int64]:
    """Which tones fit the best placing of frames 0, 10, 20, 30 and 40 of every 51."""
    places = np.arange(5) * 10 * FRAME_S
    best = np.empty(0, np.int64)
    for time in times:
        for place in places:
            offset = (times - time + place) % MULTIFRAME_S
            away = np.abs(offset[:, None] - np.append(places, MULTIFRAME_S)).min(axis=1)
            fits = np.flatnonzero(away < 0.0003)
            if fits.size > best.size:
                best = fits
    expected = int(seconds / MULTIFRAME_S) * 5
    if best.size < max(5, 0.6 * expected, 0.6 * times.size):
        return np.empty(0, np.int64)
    return best


def carrier_offset(x: Samples, rate_hz: float) -> float | None:
    """Centre of a GMSK signal at the GSM bit rate, from the two lines 270.833 kHz apart in its
    square."""
    size = round(512e-6 * rate_hz)
    rows = min(4000, x.size // size)
    if rows < 8:
        return None
    square = (x[: rows * size] ** 2).reshape(rows, size) * np.hanning(size).astype(np.float32)
    power = (np.abs(fft.fft(square, 2 * size, axis=1)) ** 2).mean(axis=0)
    ground = ndimage.median_filter(power, 41, mode="wrap")
    height = power / np.maximum(ground, 1e-30)
    step = rate_hz / (2 * size)
    centres = np.arange(-round(60_000 / step), round(60_000 / step) + 1)
    apart = round(BIT_HZ / 2 / step)
    pair = np.minimum(
        height[(centres - apart) % (2 * size)], height[(centres + apart) % (2 * size)]
    )
    top = int(np.argmax(pair))
    return float(centres[top] * step / 2) if pair[top] > 3 else None


def training_slots(y: Samples) -> tuple[float, int]:
    """How well a training sequence shows at one moment of every slot, and in how many slots."""
    period = SLOT_S * RATE
    best = 0.0, 0
    for bits in TRAINING:
        match, power = _alike(y, _template(bits))
        rows = int((match.size - period - 1) / period)
        if rows < 20:
            return 0.0, 0
        starts = np.rint(np.arange(rows) * period).astype(np.int64)[:, None] + np.arange(313)
        matches, powers = match[starts], power[starts]
        profile = matches.sum(axis=0) / np.maximum(powers.sum(axis=0), 1e-30)
        top = int(np.argmax(profile))
        if profile[top] > best[0]:
            good = matches[:, top] > 0.5 * np.maximum(powers[:, top], 0.2 * powers.max())
            best = float(profile[top]), int(good.sum())
    return best


class Gsm:
    """GSM carriers: beacons by their tones, others by their training sequences."""

    name = "gsm"
    version = 1
    scope = "channel"
    types = ("gsm", "gsm-r")
    needs = ()
    facts: Mapping[str, Fact] = {
        "tones": Fact("tone bursts", 5, 100),
        "sync_bursts": Fact("synchronisation bursts", 0, 100),
        "slots": Fact("slots in use", 20, 10_000),
        "sync_ms": Fact("ms", 40, 60),
        "symbol_rate_hz": Fact("Hz", 270_000, 271_700),
    }

    def wants(self, candidate: Candidate) -> bool:
        return 80_000 <= candidate.width_hz <= 1_200_000 and candidate.on_air_s > 0.1

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        rate = float(subject.rate_hz)
        piece = max(subject.pieces, key=lambda p: p.stop - p.start)
        x = subject.iq[piece][: round(2.0 * rate)]
        found = find_tones(x, rate)
        fits = match_multiframe(found.times, x.size / rate) if found else np.empty(0, np.int64)
        if found and fits.size:
            offset = found.hz - TONE_HZ
            y = _to_two_a_bit(x, rate, offset)
            facts: dict[str, FactValue] = {
                "tones": int(fits.size),
                "sync_bursts": self._sync_bursts(y, found.times[fits]),
                "sync_ms": round(10 * FRAME_S * 1000, 2),
                "carries": "control",
            }
            yield self._found(subject, offset, score_count(int(fits.size), 5), facts)
            return
        if subject.candidate.width_hz > 450_000:
            return  # several carriers at once have no lines of their own
        x = x[: round(rate)]
        centre = carrier_offset(x, rate)
        if centre is None:
            return
        alike, slots = training_slots(_to_two_a_bit(x, rate, centre))
        if alike > 0.25 and slots >= 20:
            facts = {"slots": slots, "symbol_rate_hz": round(BIT_HZ, 1)}
            yield self._found(subject, centre, score_count(slots, 20), facts)

    def _sync_bursts(self, y: Samples, tones: NDArray[np.float64]) -> int:
        """How many tones are followed one frame later by the long training sequence."""
        match, power = _alike(y, _template(SYNC))
        # from the middle of one burst to the first bit of the sequence, 42 bits into the next
        starts = np.rint((tones + FRAME_S + (42 - 74) / BIT_HZ) * RATE).astype(np.int64)
        count = 0
        for start in starts[(starts > 200) & (starts < match.size - 200)]:
            near = slice(start - 160, start + 160)
            count += bool(np.max(match[near] / np.maximum(power[near], 1e-30)) > 0.5)
        return count

    def _found(
        self, subject: Channel, offset: float, score: float, facts: Mapping[str, FactValue]
    ) -> Evidence:
        carrier = subject.centre_hz + offset
        railway = RAILWAY_HZ[0] <= carrier < RAILWAY_HZ[1]
        return Evidence("gsm-r" if railway else "gsm", Certainty.MEASURED, score, facts)


# LTE and NR --------------------------------------------------------------------------------------

SYNC_LEAST = 0.1  # noise averages 1/62 or 1/127


def _lte_primary() -> list[NDArray[np.complex128]]:
    """The three Zadoff-Chu sequences of TS 36.211 clause 6.11.1, with the empty centre carrier."""
    n = np.arange(63)
    out = [np.exp(-1j * np.pi * root * n * (n + 1) / 63) for root in (25, 29, 34)]
    for sequence in out:
        sequence[31] = 0
    return out


def _nr_primary() -> list[NDArray[np.complex128]]:
    """The three shifts of one m-sequence of TS 38.211 clause 7.4.2.2."""
    x = [0, 1, 1, 0, 1, 1, 1]
    while len(x) < 127:
        x.append((x[-3] + x[-7]) % 2)
    values = 1.0 - 2.0 * np.array(x)
    return [np.roll(values, -43 * shift).astype(np.complex128) for shift in range(3)]


def _search(
    cells: NDArray[np.complex64],
    sequences: list[NDArray[np.complex128]],
    delays_s: NDArray[np.float64],
    spacing_hz: int,
    period: int,
) -> float:
    """Best agreement with a sequence at any carrier, averaged over rows that are period apart.

    A small error in the timing turns the phase from carrier to carrier, so a few delays are tried.
    """
    length = sequences[0].size
    size = fft.next_fast_len(cells.shape[1] + length)
    spectrum = fft.fft(cells, size, axis=1)
    count = cells.shape[1] - length + 1
    rows = cells.shape[0] // period * period
    used = (np.abs(sequences[0]) > 0).astype(np.float32)
    run = np.abs(cells) ** 2
    energy = fft.ifft(fft.fft(run, size, axis=1) * np.conj(fft.fft(used, size)), axis=1).real
    energy = energy[:, :count]
    energy = np.maximum(energy, 0.1 * float(np.median(energy)) + 1e-30) * float(used.sum())
    best = 0.0
    for sequence in sequences:
        for delay in delays_s:
            turned = sequence * np.exp(2j * np.pi * spacing_hz * delay * np.arange(length))
            against = np.conj(fft.fft(turned.astype(np.complex64), size))
            match = np.abs(fft.ifft(spectrum * against, axis=1)[:, :count]) ** 2 / energy
            folded = match[:rows].reshape(-1, period, count).mean(axis=0)
            best = max(best, float(folded.max()))
    return best


def find_sync(
    piece: Piece,
    place: Candidate,
    prefix: Prefix,
    band_hz: float,
    spacing_hz: int,
    limit_hz: float,
) -> tuple[str, float] | None:
    """Look for the primary synchronisation signal of LTE, then of NR, on every carrier in a patch.

    band_hz is the centre of the band the prefix was measured in. Gives the type and the period in
    ms.
    """
    size = 2 * int(min(place.width_hz + 200_000, limit_hz) // (2 * spacing_hz))
    rate = float(size * spacing_hz)
    if size < 63:
        return None
    # the prefix tells where the carriers lie between the steps of a grid through band_hz
    error = prefix.turn / (2 * np.pi) * spacing_hz + band_hz - place.centre_hz
    error = (error + spacing_hz / 2) % spacing_hz - spacing_hz / 2
    x = piece.cut(place.centre_hz, rate)
    symbols = slot_symbols(spacing_hz)
    slots = int((x.size / rate - prefix.start / CELL_RATE) / 0.0005) - 1
    begin = prefix.start / CELL_RATE + 0.0005 * np.arange(slots)
    middle = np.array([start + length / 2 for start, length in symbols])
    at = np.rint((begin[:, None] + middle).ravel() * rate).astype(np.int64)
    x = x * np.exp(-2j * np.pi * error / rate * np.arange(x.size)).astype(np.complex64)
    cells = fft.fftshift(fft.fft(x[at[:, None] + np.arange(size)], axis=1), axes=1)
    early = symbols[-1][1] / 2  # the transform starts inside the prefix

    # All symbols are searched, not only the last of a slot: the prefix pattern looks nearly the
    # same when it is moved by a whole symbol, so the start of the slot is not certain.
    delays = np.arange(-2, 3, dtype=np.float64) * 0.5e-6 - early
    lte = spacing_hz == 15_000
    if lte and _search(cells, _lte_primary(), delays, 15_000, 10 * len(symbols)) > SYNC_LEAST:
        return "lte", 5.0
    if size < 127:
        return None
    if _search(cells, _nr_primary(), delays, spacing_hz, 40 * len(symbols)) > SYNC_LEAST:
        return "nr", 20.0
    return None


class Cellular:
    """LTE and NR: a cyclic prefix, then the primary synchronisation signal."""

    name = "cellular"
    version = 1
    scope = "slice"
    types = ("lte", "nr", "ofdm")
    needs = ()
    facts: Mapping[str, Fact] = FACTS

    def wants(self, candidate: Candidate) -> bool:
        return candidate.width_hz > 100_000

    def examine(self, subject: SliceSubject, context: Context) -> Iterator[Evidence]:
        survey = subject.survey
        if survey.seconds < SHORTEST_S:
            return
        piece = Piece(subject, look_at(survey, LOOK_S), LOOK_S)
        done: list[Candidate] = []
        for centre in bands(survey, CELL_RATE):
            if any(c.low_hz < centre < c.high_hz for c in done):
                continue
            x = piece.cut(centre, CELL_RATE)
            for spacing in (15_000, 30_000):
                prefix = cellular_prefix(x, spacing)
                if not prefix.clear:
                    continue
                place = extent(survey, centre, CELL_RATE, 20e6, prefix)
                if seen(done, place):
                    break
                # the band that found the signal may lie half outside it
                again = cellular_prefix(piece.cut(place.centre_hz, CELL_RATE), spacing)
                at = centre
                if again.clear:
                    prefix, at = again, place.centre_hz
                    place = patch(survey, place.low_hz, place.high_hz, prefix)
                found = find_sync(piece, place, prefix, at, spacing, survey.rate_hz)
                name = "ofdm"
                facts: dict[str, FactValue] = {"spacing_hz": spacing, "prefix_ratio": 0.0703}
                if found:
                    name, facts["sync_ms"] = found
                done.append(place)
                score = score_db(20 * float(np.log10(prefix.contrast / CONTRAST)))
                yield Evidence(name, Certainty.MEASURED, score, facts, attach(subject, place))
                break


DETECTORS = (Gsm(), Cellular())
