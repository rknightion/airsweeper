"""DAB, DVB-T, DVB-T2, and OFDM signals of no known system.

Standards: ETSI EN 300 401 V2.1.1 (DAB, clause 14.2), ETSI EN 300 744 V1.6.2 (DVB-T, clauses 4.4 and
4.5) and ETSI EN 302 755 V1.4.1 (DVB-T2, clauses 9.5 and 9.8).

Every OFDM symbol starts with a copy of its own end, the cyclic prefix. So samples one useful symbol
apart are alike during the prefix and unlike the rest of the time, whatever the level of the noise
floor. That works inside a signal that is wider than the whole recording. The prefix finds the
signal; then something only one system has names it: the null symbol of DAB every 96 ms, the
scattered pilots of DVB-T, the long symbols or the P1 symbol of DVB-T2.

The cellular detector uses the same tools, so they are written for both.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cached_property

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage

from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import (
    Candidate,
    Certainty,
    Evidence,
    Fact,
    FactValue,
    Span,
    score_db,
)
from airsweeper.survey import Survey

type Samples = NDArray[np.complex64]

LOOK_S = 0.224  # holds a whole number of every useful symbol length tested here
SHORTEST_S = 0.25
BAND_HZ = 1_250_000.0  # every useful symbol length is a whole number of samples at this rate
SMOOTH_HZ = 20_000.0
CONTRAST = 8.0  # noise reaches this about once in 1e19 tries
LEAST_ALIKE = 0.15


class Piece:
    """The transform of a stretch of a recording, from which any band can be cut at any rate."""

    def __init__(self, subject: SliceSubject, start_s: float, seconds: float) -> None:
        iq = subject.read(start_s, seconds)
        self.seconds = iq.size / subject.survey.rate_hz
        self.centre_hz = subject.survey.centre_hz
        self.spectrum = fft.fft(iq)

    def cut(self, centre_hz: float, rate_hz: float, level: bool = True) -> Samples:
        """Samples of the band of rate_hz around centre_hz.

        level brings every 20 kHz of the band to the same power. A strong narrow signal inside the
        band then counts for no more than its width.
        """
        size = self.spectrum.size
        middle = round((centre_hz - self.centre_hz) * self.seconds)
        count = round(rate_hz * self.seconds)
        offsets = middle - count // 2 + np.arange(count)
        inside = np.abs(offsets) < size // 2
        part = np.where(inside, self.spectrum[offsets % size], 0)
        if level:
            power = part.real**2 + part.imag**2
            near = ndimage.uniform_filter1d(power, max(3, round(SMOOTH_HZ * self.seconds)))
            part = part / np.sqrt(near + 1e-12 * float(near.max()) + 1e-30)
        return fft.ifft(np.roll(part, -(count // 2))).astype(np.complex64)


@dataclass(frozen=True, slots=True)
class Prefix:
    """How clearly a cyclic prefix shows."""

    alike: float = 0.0  # correlation inside the prefix, 1 without noise
    contrast: float = 0.0  # the same over its typical value elsewhere
    start: int = 0  # sample where the pattern begins
    turn: float = 0.0  # phase over one useful symbol, from the frequency error

    @property
    def clear(self) -> bool:
        return self.contrast > CONTRAST and self.alike > LEAST_ALIKE


NOTHING = Prefix()


def product(x: Samples, lag: int) -> Samples:
    return np.conj(x[:-lag]) * x[lag:]


def find_prefix(
    products: Samples,
    power: float,
    period: float,
    windows: list[tuple[float, float]],
    chunk: int,
) -> Prefix:
    """Fold products of samples one symbol apart, and look for windows (start, length) where they
    agree.

    Each chunk is judged alone and the best one counts, so a break in the rhythm, such as a null
    symbol, does no harm. With one window there must be one peak: slots with a training sequence
    give several.
    """
    wide = round(period)
    mask = np.zeros(wide, np.float32)
    for start, length in windows:
        mask[np.arange(round(start), round(start + length)) % wide] = 1
    weight = float(mask.sum()) * max(power, 1e-30)
    against = np.conj(fft.fft(mask))
    best = NOTHING
    chunk = products.size // max(1, round(products.size / chunk))
    for first in range(0, products.size - chunk + 1, chunk):
        rows = int((chunk - wide - 1) / period)
        if rows < 3:
            break
        starts = first + np.rint(np.arange(rows) * period).astype(np.int64)
        folded = np.lib.stride_tricks.sliding_window_view(products, wide)[starts].mean(axis=0)
        inside = fft.ifft(fft.fft(folded) * against) / weight
        size = np.abs(inside)
        top = int(np.argmax(size))
        contrast = float(size[top] / max(float(np.median(size)), 1e-9))
        if contrast <= best.contrast:
            continue
        if len(windows) == 1:
            reach = round(1.3 * windows[0][1]) + 1
            elsewhere = np.roll(size, -top)[reach : wide - reach]
            if elsewhere.size and elsewhere.max() > 0.5 * size[top]:
                continue
        best = Prefix(float(size[top]), contrast, first + top, float(np.angle(inside[top])))
    return best


def repeats(x: Samples, rate_hz: float, after_s: float, until_s: float) -> float:
    """The most that samples agree with later ones, over a range of delays.

    Pulses from power supplies and displays repeat the same waveform, and then agree at delays far
    longer than a symbol. The symbols of a real signal differ from each other, but for a few pilots.
    """
    spectrum = fft.fft(x)
    alike = np.abs(fft.ifft(spectrum.real**2 + spectrum.imag**2))
    return float(alike[round(after_s * rate_hz) : round(until_s * rate_hz)].max() / alike[0])


# Prefix lengths of a 0.5 ms slot in units of 1/30.72 MHz: TS 36.211 table 6.12-1 and TS 38.211
# clause 5.3.1
def slot_symbols(spacing_hz: int) -> list[tuple[float, float]]:
    """Start and length in seconds of every cyclic prefix in half a millisecond of LTE or NR."""
    unit = 1 / 30.72e6
    count, useful, short = 7 * spacing_hz // 15_000, 2048 * 15_000 // spacing_hz, 144
    short = short * 15_000 // spacing_hz
    out, at = [], 0
    for index in range(count):
        length = short + (16 if index == 0 else 0)
        out.append((at * unit, length * unit))
        at += length + useful
    return out


CELL_RATE = 1_200_000.0


def cellular_prefix(x: Samples, spacing_hz: int) -> Prefix:
    """The cyclic prefix of LTE or NR in samples at CELL_RATE."""
    windows = [(a * CELL_RATE, b * CELL_RATE) for a, b in slot_symbols(spacing_hz)]
    lag = round(CELL_RATE / spacing_hz)
    power = float(np.mean(np.abs(x) ** 2))
    found = find_prefix(product(x, lag), power, CELL_RATE * 0.0005, windows, x.size)
    # reference signals come again after 5 or 10 ms, but not sooner
    if found.clear and repeats(x, CELL_RATE, 1.3 / spacing_hz, 0.0049) > 0.5 * min(
        1.0, found.alike
    ):
        return NOTHING
    return found


def usable_edges(survey: Survey) -> tuple[float, float]:
    part = survey.freqs[survey.usable]
    return float(part[0]), float(part[-1])


def bands(survey: Survey, width_hz: float) -> list[float]:
    """Centres of overlapping bands that cover the usable slice."""
    low, high = usable_edges(survey)
    if high - low <= width_hz:
        return [(low + high) / 2]
    count = int(np.ceil((high - low - width_hz) / (width_hz / 2))) + 1
    return np.linspace(low + width_hz / 2, high - width_hz / 2, count).tolist()


def look_at(survey: Survey, seconds: float) -> float:
    """Start of the stretch in which most of the slice is busiest."""
    rows = np.median(survey.waterfall_db[:, survey.usable].astype(np.float32), axis=1)
    span = min(rows.size, max(1, round(seconds / survey.row_s)))
    means = np.convolve(rows, np.ones(span) / span, mode="valid")
    start = float(np.argmax(means)) * survey.row_s
    return max(0.0, min(start, survey.seconds - seconds))


def extent(
    survey: Survey, centre_hz: float, width_hz: float, most_hz: float, prefix: Prefix
) -> Candidate:
    """The patch of raised spectrum around a band, with edges half way down to the quietest part.

    A signal that fills the slice hides the noise floor, so its edges are those of the usable slice.
    """
    low_hz, high_hz = usable_edges(survey)
    first = survey.usable.start
    level = 10 ** (survey.mean_db[survey.usable].astype(np.float64) / 10)
    level = 10 * np.log10(
        ndimage.uniform_filter1d(level, max(3, round(50_000 / survey.bin_hz)), mode="nearest")
    )
    a = survey.index(max(low_hz, centre_hz - width_hz / 2)) - first
    b = survey.index(min(high_hz, centre_hz + width_hz / 2)) - first + 1
    top, bottom = float(np.percentile(level[a:b], 90)), float(level.min())
    on = level > top - np.clip((top - bottom) / 2, 2.0, 4.0)
    # close short dips, which fading and idle carriers make, but not the gap between two channels
    gap = round(120_000 / survey.bin_hz)
    edges = np.flatnonzero(np.diff(np.concatenate([[0], on.astype(np.int8), [0]])))
    runs: list[list[int]] = []
    for start, stop in edges.reshape(-1, 2).tolist():
        if runs and start - runs[-1][1] < gap:
            runs[-1][1] = stop
        else:
            runs.append([start, stop])
    start, stop = max(runs, key=lambda r: min(r[1], b) - max(r[0], a))
    half = survey.bin_hz / 2
    left = float(survey.freqs[first + start]) - half
    right = float(survey.freqs[first + stop - 1]) + half
    if right - left > 1.1 * most_hz:  # two neighbours without a gap
        left, right = max(left, centre_hz - most_hz / 2), min(right, centre_hz + most_hz / 2)
    return patch(survey, left, right, prefix)


def patch(survey: Survey, low_hz: float, high_hz: float, prefix: Prefix) -> Candidate:
    """A new candidate that is on air all the time.

    Where the signal hides the floor, its ratio to the noise comes from how alike the two ends of a
    symbol are.
    """
    i, j = survey.index(low_hz), survey.index(high_hz) + 1
    raised = float(np.mean(survey.mean_db[i:j] - survey.floor_db[i:j]))
    alike = min(prefix.alike, 0.99)
    ratio = max(10 ** (raised / 10) - 1, alike / (1 - alike))
    return Candidate(
        id=-1,
        low_hz=round(low_hz),
        high_hz=round(high_hz),
        centre_hz=round((low_hz + high_hz) / 2),
        snr_db=10 * float(np.log10(max(ratio, 1e-3))),
        peak_db=float(survey.max_db[i:j].max()),
        duty=1.0,
        spans=(Span(0.0, survey.seconds),),
        origin="detector",
    )


def seen(done: Iterable[Candidate], place: Candidate) -> bool:
    """Whether a neighbouring band has already led to this signal."""
    return any(
        min(c.high_hz, place.high_hz) - max(c.low_hz, place.low_hz) > 0.5 * place.width_hz
        for c in done
    )


def attach(subject: SliceSubject, new: Candidate) -> Candidate:
    """The candidate that is already there, when one has nearly the same edges."""
    for c in subject.candidates:
        shared = min(c.high_hz, new.high_hz) - max(c.low_hz, new.low_hz)
        if shared > 0.85 * max(c.width_hz, new.width_hz):
            return c
    return new


FACTS: Mapping[str, Fact] = {
    "spacing_hz": Fact("Hz", 100, 100_000),
    "prefix_ratio": Fact("", 0.005, 0.3),
    "sync_ms": Fact("ms", 1, 300),
}


@dataclass(frozen=True, slots=True)
class System:
    """One useful symbol length and the guard intervals it may have."""

    useful_us: float
    guards: tuple[float, ...]
    mode: str
    channel_hz: float
    t2: bool = False


_T = (1 / 4, 1 / 8, 1 / 16, 1 / 32)
_T2 = (1 / 128, 1 / 32, 1 / 16, 19 / 256, 1 / 8, 19 / 128)
TELEVISION = (
    System(896.0, _T, "8k", 7_610_000),
    System(224.0, _T, "2k", 7_610_000),
    System(1024.0, _T, "8k", 6_660_000),  # 7 MHz channels
    System(256.0, _T, "2k", 6_660_000),
    System(3584.0, _T2[:-1], "32k", 7_770_000, t2=True),
    System(1792.0, (*_T2, 1 / 4), "16k", 7_770_000, t2=True),
    System(4096.0, _T2[:-1], "32k", 6_800_000, t2=True),
    System(2048.0, (*_T2, 1 / 4), "16k", 6_800_000, t2=True),
)
DAB_USEFUL_US, DAB_GUARD_US, DAB_FRAME_S = 1000.0, 504 / 2.048, 0.096
DAB_HZ = 1_536_000.0


def _ordinary(x: Samples, useful_us: float, guards: Iterable[float]) -> tuple[Prefix, float]:
    """The best prefix over some guard intervals, and which one it was."""
    lag = round(useful_us * BAND_HZ / 1e6)
    products = product(x, lag)
    power = float(np.mean(np.abs(x) ** 2))
    best = NOTHING, 0.0
    chunk = round((0.112 if useful_us > 1500 else 0.056) * BAND_HZ)
    for guard in guards:
        found = find_prefix(products, power, lag * (1 + guard), [(0, lag * guard)], chunk)
        if found.contrast > best[0].contrast:
            best = found, guard
    if best[0].clear and _same_again(x, useful_us / 1e6, best[0]):
        return NOTHING, 0.0
    return best


def _same_again(x: Samples, useful_s: float, prefix: Prefix) -> bool:
    until = max(0.0049, 3.5 * useful_s)
    return repeats(x, BAND_HZ, 1.3 * useful_s, until) > 0.5 * min(1.0, prefix.alike)


def null_symbols(piece: Piece, centre_hz: float) -> tuple[int, float]:
    """How many frames of 96 ms have the DAB null symbol in the same place, and how deep it is."""
    x = piece.cut(centre_hz, BAND_HZ, level=False)
    step = round(BAND_HZ / 10_000)
    power = (np.abs(x[: x.size // step * step]) ** 2).reshape(-1, step).mean(axis=1)
    power = ndimage.uniform_filter1d(power, 9)
    slots = round(DAB_FRAME_S * 10_000)
    frames = power.size // slots
    if frames < 3:
        return 0, 1.0
    rows = power[: frames * slots].reshape(frames, slots)
    rows = rows / np.median(rows, axis=1, keepdims=True)
    profile = np.median(rows, axis=0)
    dip = int(np.argmin(profile))
    if np.mean(profile < 0.7) > 0.03:  # 1.3 ms of 96 ms
        return 0, 1.0
    return int(np.count_nonzero(rows[:, dip] < 0.6)), float(profile[dip])


def scattered_pilots(x: Samples, useful_us: float, guard: float, prefix: Prefix) -> float:
    """Power of the DVB-T cells k = 3 (l mod 4) + 12 p over that of the others; 16/9 without
    noise."""
    lag = round(useful_us * BAND_HZ / 1e6)
    whole = find_prefix(product(x, lag), 1.0, lag * (1 + guard), [(0, lag * guard)], x.size - lag)
    period = lag * (1 + guard)
    rows = int((x.size - whole.start - lag * guard) / period) - 1
    if rows < 8:
        return 1.0
    x = x * np.exp(-1j * prefix.turn / lag * np.arange(x.size)).astype(np.complex64)
    starts = whole.start + np.rint(np.arange(rows) * period + lag * guard / 2).astype(np.int64)
    cells = fft.fft(x[starts[:, None] + np.arange(lag)], axis=1)
    k = np.rint(np.fft.fftfreq(lag, 1 / lag)).astype(np.int64)
    # pilots of one kind stay on one value of k - 3 l when counted modulo 12
    kind = (k[None, :] - 3 * np.arange(rows)[:, None]) % 12
    power = np.bincount(kind.ravel(), (np.abs(cells) ** 2).ravel(), 12)
    power /= np.bincount(kind.ravel(), minlength=12)
    return float(power.max() / np.median(power))


PILOTS_LEAST = 1.25  # noise and data give 1.00 to 1.03
P1_RATE = 1_900_000.0
P1_LEAST = 0.45


def p1_symbols(piece: Piece, centre_hz: float, channel_hz: float) -> list[float]:
    """Times of DVB-T2 preamble symbols in a piece, in seconds.

    P1 is a symbol of 1,024 T between shifted copies of its first 542 T and last 482 T.
    """
    unit = 7 / 64e6 if channel_hz > 7e6 else 1 / 8e6
    x = piece.cut(centre_hz, P1_RATE)
    spectrum = fft.fft(x)
    freqs = np.fft.fftfreq(x.size, 1 / P1_RATE)
    turn = np.exp(2j * np.pi * (np.arange(x.size) / (P1_RATE * 1024 * unit) % 1.0))
    parts = []
    for span, start, shift in ((542, 0, turn), (482, 1084, np.conj(turn))):
        later = fft.ifft(spectrum * np.exp(2j * np.pi * freqs * span * unit))
        run = np.cumsum(np.conj(x) * later * shift)
        width = round(span * unit * P1_RATE)
        parts.append(np.abs(np.roll(run, -width - round(start * unit * P1_RATE))
                            - np.roll(run, -round(start * unit * P1_RATE))) / width)  # fmt: skip
    # a radar pulse is far above the mean, and its sweep agrees with itself in one of the two parts only
    whole = round(2048 * unit * P1_RATE)
    around = np.concatenate([[0], np.cumsum(np.abs(x) ** 2, dtype=np.float64)])
    around = np.append(around[whole:] - around[:-whole], np.zeros(whole))[: x.size] / whole
    level = np.maximum(around, float(np.mean(np.abs(x) ** 2)))
    total = (542 * parts[0] + 482 * parts[1]) / 1024 / level
    total[np.minimum(*parts) < 0.5 * P1_LEAST * level] = 0
    total[-round(2048 * unit * P1_RATE) :] = 0
    out: list[float] = []
    high = np.flatnonzero(total > P1_LEAST)
    for at in high[np.argsort(-total[high])][:2000]:
        if all(abs(at / P1_RATE - other) > 0.001 for other in out):
            out.append(float(at) / P1_RATE)
    return sorted(out)


def unknown_prefix(x: Samples) -> tuple[Prefix, float, float] | None:
    """Look for a cyclic prefix of any useful symbol from 25 us to 4 ms: prefix, useful time,
    guard."""
    spectrum = fft.fft(x)
    alike = np.abs(fft.ifft(spectrum.real**2 + spectrum.imag**2))
    alike /= alike[0]
    low, high = round(25e-6 * BAND_HZ), round(4e-3 * BAND_HZ)
    part = alike[low:high].copy()
    needed = 6 / np.sqrt(x.size)
    power = float(np.mean(np.abs(x) ** 2))
    for _ in range(5):
        lag = low + int(np.argmax(part))
        if alike[lag] < needed:
            return None
        part[max(0, lag - low - 2) : lag - low + 3] = 0
        products = product(x, lag)
        # the products pulse once a symbol, which gives the length of symbol and prefix together
        lines = np.abs(fft.fft(products))
        lines = lines[1 : lines.size // 2] + lines[: lines.size // 2 : -1][: lines.size // 2 - 1]
        first, last = products.size / (1.27 * lag), products.size / (1.004 * lag)
        a, b = int(first), min(int(last) + 1, lines.size)
        if b - a < 3:
            continue
        line = a + int(np.argmax(lines[a:b])) + 1
        for fine in np.linspace(-0.5, 0.5, 9):
            period = products.size / (line + fine)
            guard = period - lag
            if guard < max(2.0, lag / 140):
                continue
            # Whole waveforms that repeat can give a short false prefix. If
            # samples agree more near the full period than at the useful delay,
            # the correlation does not distinguish a prefix from repetition.
            full = alike[round(period - guard / 2) : round(period + guard / 2) + 1]
            if full.max() > alike[lag]:
                continue
            found = find_prefix(products, power, period, [(0, guard)], x.size // 2)
            if found.clear and not _same_again(x, lag / BAND_HZ, found):
                return found, lag / BAND_HZ, float(period / lag - 1)
    return None


def _without_pulses(x: Samples) -> Samples:
    """Blank rare moments far above the rest. Radar pulses agree with each other at some delays, like a prefix."""
    step = round(0.0002 * BAND_HZ)
    rows = x[: x.size // step * step].reshape(-1, step)
    power = (np.abs(rows) ** 2).mean(axis=1)
    loud = power > 3 * np.median(power)
    if not 0 < loud.mean() < 0.1:
        return x
    out = rows.copy()
    out[loud] = 0
    return np.append(out.ravel(), x[out.size :])


class _Look:
    """The two pieces of the recording a slice is judged on. The longer one is read only when
    needed."""

    def __init__(self, subject: SliceSubject) -> None:
        self.subject = subject
        self.survey = subject.survey
        self.short = Piece(subject, look_at(self.survey, LOOK_S), LOOK_S)

    @cached_property
    def long(self) -> Piece:
        seconds = min(4 * LOOK_S, self.survey.seconds)
        return Piece(self.subject, look_at(self.survey, seconds), seconds)


class Ofdm:
    """Finds cyclic prefixes in every part of the slice and names the system."""

    name = "ofdm"
    version = 2
    scope = "slice"
    types = ("dab", "dvb-t", "dvb-t2", "ofdm")
    needs = ()
    facts: Mapping[str, Fact] = {
        **FACTS,
        "mode": Fact(words=frozenset({"1", "2k", "8k", "16k", "32k"})),
        "nulls": Fact("null symbols", 3, 20),
        "preambles": Fact("P1 symbols", 1, 100),
    }

    def wants(self, candidate: Candidate) -> bool:
        return candidate.width_hz > 100_000

    def examine(self, subject: SliceSubject, context: Context) -> Iterator[Evidence]:
        if subject.survey.seconds < SHORTEST_S:
            return
        look = _Look(subject)
        done: list[Candidate] = []
        for centre in bands(look.survey, BAND_HZ):
            if any(c.low_hz < centre < c.high_hz for c in done):
                continue
            narrow = look.short.cut(centre, CELL_RATE)
            if any(cellular_prefix(narrow, spacing).clear for spacing in (15_000, 30_000)):
                continue  # the cellular detector names these
            found = self._band(look, look.short.cut(centre, BAND_HZ), centre)
            if found and found.candidate and not seen(done, found.candidate):
                done.append(found.candidate)
                yield found

    def _band(self, look: _Look, x: Samples, centre: float) -> Evidence | None:
        x = _without_pulses(x)
        prefix, guard = _ordinary(x, DAB_USEFUL_US, (DAB_GUARD_US / DAB_USEFUL_US,))
        if prefix.clear:
            x, prefix, place = self._settle(look, centre, DAB_USEFUL_US, guard, DAB_HZ, prefix)
            nulls, depth = null_symbols(look.long, place.centre_hz)
            more: dict[str, FactValue] = {}
            if nulls >= max(3, 0.8 * int(look.long.seconds / DAB_FRAME_S)) and depth < 0.5:
                more = {"mode": "1", "nulls": nulls, "sync_ms": 96.0}
            name = "dab" if more else "ofdm"
            return self._found(look, name, prefix, DAB_USEFUL_US, guard, place, more)
        for system in TELEVISION:
            useful = system.useful_us
            prefix, guard = _ordinary(x, useful, system.guards)
            if not prefix.clear:
                continue
            x, prefix, place = self._settle(look, centre, useful, guard, system.channel_hz, prefix)
            more = {"mode": system.mode}
            if not system.t2 and scattered_pilots(x, useful, guard, prefix) > PILOTS_LEAST:
                return self._found(look, "dvb-t", prefix, useful, guard, place, more)
            preamble = self._preamble(look, place.centre_hz, system.channel_hz)
            if not system.t2 and not preamble:
                return self._found(look, "ofdm", prefix, useful, guard, place)
            return self._found(look, "dvb-t2", prefix, useful, guard, place, more | preamble)
        unknown = unknown_prefix(x)
        if unknown is None:
            return None
        prefix, useful_s, guard = unknown
        place = extent(look.survey, centre, BAND_HZ, 20e6, prefix)
        if place.width_hz < 150_000:
            return None
        more = self._preamble(look, place.centre_hz, 7_610_000) if place.width_hz > 1e6 else {}
        name = "dvb-t2" if more else "ofdm"
        return self._found(look, name, prefix, useful_s * 1e6, guard, place, more)

    def _settle(
        self,
        look: _Look,
        centre: float,
        useful_us: float,
        guard: float,
        most_hz: float,
        prefix: Prefix,
    ) -> tuple[Samples, Prefix, Candidate]:
        """Measure again in the middle of the signal, since the band that found it may lie half
        outside."""
        place = extent(look.survey, centre, BAND_HZ, most_hz, prefix)
        x = _without_pulses(look.short.cut(place.centre_hz, BAND_HZ))
        again, _ = _ordinary(x, useful_us, (guard,))
        if not again.clear:
            return look.short.cut(centre, BAND_HZ), prefix, place
        return x, again, patch(look.survey, place.low_hz, place.high_hz, again)

    def _preamble(self, look: _Look, centre: float, channel_hz: float) -> dict[str, FactValue]:
        """Facts from the DVB-T2 preamble; empty when there is none."""
        times = p1_symbols(look.long, centre, channel_hz)
        if not times:
            return {}
        out: dict[str, FactValue] = {"preambles": len(times)}
        if len(times) > 1:
            out["sync_ms"] = round(float(np.median(np.diff(times))) * 1000, 2)
        return out

    def _found(
        self,
        look: _Look,
        type_id: str,
        prefix: Prefix,
        useful_us: float,
        guard: float,
        place: Candidate,
        more: Mapping[str, FactValue] | None = None,
    ) -> Evidence | None:
        low, high = usable_edges(look.survey)
        cut_off = place.low_hz - low < 100_000 or high - place.high_hz < 100_000
        if type_id.startswith("dvb") and (
            place.snr_db < 0 or place.width_hz < (0.6 * min(high - low, 5e6) if cut_off else 5e6)
        ):
            return None  # a television channel is wide and even; this is a trace of something else
        facts: dict[str, FactValue] = {
            "spacing_hz": round(1e6 / useful_us, 1),
            "prefix_ratio": round(guard, 4),
            **(more or {}),
        }
        score = score_db(20 * float(np.log10(prefix.contrast / CONTRAST)))
        where = attach(look.subject, place)
        return Evidence(type_id, Certainty.MEASURED, score, facts, where)


DETECTORS = (Ofdm(),)
