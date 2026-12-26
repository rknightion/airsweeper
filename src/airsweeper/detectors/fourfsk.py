"""Digital voice on 4-level FSK and its relatives: DMR, dPMR, NXDN, P25, YSF, D-STAR and M17.

Standards: ETSI TS 102 361-1 V2.5.1 and 102 361-2 (DMR), ETSI TS 102 658 V2.6.1 (dPMR), NXDN TS 1-A
version 1.3, TIA-102.BAAA-A (P25 phase 1), JARL D-STAR technical requirements, Yaesu Amateur Radio
Digital Specifications 1.02 (YSF) and the M17 specification 2.2. The sync word and slot order of P25
phase 2 are as op25 documents them.

A few seconds of the channel are turned into frequency against time. A sync word is found by
correlation that ignores level and offset, so a tuning error does no harm. Each sync word then gives
the level spacing, the centre and the polarity for reading the symbols that follow it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import cache, partial
from itertools import pairwise

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage, signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact, score_count

type Floats = NDArray[np.floating]
type Ints = NDArray[np.integer]
type Response = Callable[[Floats], Floats]

SECONDS = 5.0  # enough for several sync words of every mode here

# ---------------------------------------------------------------- receive filters


def _roll(f: Floats, baud: float, alpha: float) -> Floats:
    x = (f / baud - (1 - alpha) / 2) / alpha
    return 0.5 + 0.5 * np.cos(np.pi * np.clip(x, 0, 1))


def root_cosine(baud: float, alpha: float) -> Response:
    return lambda f: np.sqrt(_roll(f, baud, alpha))


def root_cosine_flat(baud: float) -> Response:
    """For transmitters that also shape with a rectangular symbol: NXDN and dPMR."""
    return lambda f: np.sqrt(_roll(f, baud, 0.2)) / np.sinc(np.minimum(f, 0.6 * baud) / baud)


def one_symbol(baud: float) -> Response:
    """Average over a symbol: the P25 receiver, and a phase difference over one symbol."""
    return lambda f: np.where(f < baud, np.sinc(f / baud), 0.0)


def low_pass(edge: float) -> Response:
    return lambda f: 0.5 + 0.5 * np.cos(np.pi * np.clip(f / edge - 0.5, 0, 1))


@dataclass(frozen=True, slots=True, eq=False)
class Waveform:
    baud: int
    sps: int
    half_hz: float  # what to keep either side of the centre before finding the frequency
    receive: Response
    inner_hz: tuple[float, float]  # believable deviation of a symbol of level 1

    @property
    def rate(self) -> int:
        return self.baud * self.sps


# ---------------------------------------------------------------- symbols


@dataclass(frozen=True, slots=True)
class Hit:
    """A sync word: where it starts, in samples, and the scale that it gives."""

    at: float
    inner: float  # Hz for a level of 1; negative if the sync word is upside down
    centre: float
    match: float  # 1 is perfect

    def as_level(self, sign: int) -> Hit:
        return Hit(self.at, sign * abs(self.inner), self.centre, self.match)


class Bank:
    """The busiest few seconds of a channel, at whatever rate a waveform needs."""

    def __init__(self, channel: Channel, seconds: float = SECONDS, *, mixed: bool = False) -> None:
        self.mixed = mixed
        self.rate = channel.rate_hz
        part = self._busiest(channel, seconds)
        self.iq = channel.iq[part]
        self.on = channel.active[part]
        spin = self.iq[1:] * np.conj(self.iq[:-1])
        turn = np.angle(np.sum(spin[self.on[1:]])) if spin.size else 0.0
        self.centre = float(turn) * self.rate / (2 * np.pi)
        self._spectra: dict[int, NDArray[np.complex64]] = {}
        self._steps: dict[tuple[int, float], tuple[Floats, NDArray[np.bool_]]] = {}
        self._symbols: dict[Waveform, Symbols] = {}

    def on_channel(self, hit: Hit, tolerance: int) -> bool:
        """Check the sync against the requested centre or the measured carrier.

        A tune to the nearest 6.25 kHz channel can be half a step out. Only
        follow the carrier inside that cell and require the original tolerance
        on the residual measured from the filtered symbols. Preserve hits
        near the requested centre even when other traffic biases the estimate.
        """
        offset = abs(self.centre + hit.centre)
        return offset <= tolerance or (offset <= 3125 and abs(hit.centre) <= tolerance)

    @staticmethod
    def _busiest(channel: Channel, seconds: float) -> slice:
        """A stretch without a join in it, since a join breaks the symbol clock."""
        size = round(seconds * channel.rate_hz)
        hop = max(1, channel.rate_hz // 4)
        best, most = slice(0, 0), -1
        for piece in channel.pieces:
            running = np.append(0, np.cumsum(channel.active[piece]))
            length = running.size - 1
            for start in range(0, max(1, length - size + hop), hop):
                stop = min(length, start + size)
                count = int(running[stop] - running[start])
                if count > most:
                    best, most = slice(piece.start + start, piece.start + stop), count
        return best

    def frequency(self, rate: int, half: float) -> tuple[Floats, NDArray[np.bool_]]:
        """Frequency against time at a new rate, in Hz from the centre."""
        if (rate, half) in self._steps:
            return self._steps[rate, half]
        quantum = self.rate // int(np.gcd(self.rate, rate))
        size = quantum * int(fft.prev_fast_len(self.iq.size // quantum))
        if size not in self._spectra:
            self._spectra[size] = fft.fft(self.iq[:size])
        points = size // quantum * (quantum * rate // self.rate)
        bins = np.fft.fftfreq(points, 1 / points).astype(np.int64)
        hz = np.abs(bins) * self.rate / size
        keep = np.clip((1.1 * half - hz) / (0.2 * half), 0, 1).astype(np.float32)
        usable = np.flatnonzero(keep)
        spectrum = np.zeros(points, np.complex64)
        source = (bins[usable] + round(self.centre * size / self.rate)) % size
        spectrum[usable] = self._spectra[size][source] * keep[usable]
        iq = fft.ifft(spectrum)
        step = np.angle(iq[1:] * np.conj(iq[:-1])) * np.float32(rate / (2 * np.pi))
        on = self.on[(np.arange(step.size) * (self.rate / rate)).astype(np.int64)]
        # between bursts there is only noise, and the receive filter would smear it into them
        self._steps[rate, half] = np.where(on, step, np.float32(0)), on
        return self._steps[rate, half]

    def symbols(self, wave: Waveform) -> Symbols:
        if wave not in self._symbols:
            step, on = self.frequency(wave.rate, wave.half_hz)
            self._symbols[wave] = Symbols(wave, step, on)
        return self._symbols[wave]


@cache
def _taps(wave: Waveform) -> NDArray[np.float32]:
    count = 12 * wave.sps
    freqs = np.abs(np.fft.fftfreq(count, 1 / wave.rate))
    taps = np.fft.fftshift(np.fft.ifft(wave.receive(freqs)).real)
    taps = np.append(taps, taps[0]) * np.hanning(count + 3)[1:-1] ** 0.2
    return (taps / taps.sum()).astype(np.float32)


class Symbols:
    """Filtered frequency against time, with the tools to find and read symbols in it."""

    def __init__(self, wave: Waveform, step: Floats, on: NDArray[np.bool_]) -> None:
        self.wave = wave
        self.sps = wave.sps
        self.on = on
        taps = _taps(wave)
        enough = step.size > 2 * taps.size
        self.x = signal.oaconvolve(step, taps, mode="same") if enough else np.zeros(0, np.float32)
        self._spread: dict[int, tuple[Floats, Floats]] = {}

    def _match(self, levels: Floats) -> tuple[Floats, Floats, Floats]:
        """Correlation from -1 to 1, level spacing and mean at every sample."""
        length, sps = levels.size, self.sps
        count = self.x.size - (length - 1) * sps
        if count < 4 * sps:
            nothing = np.zeros(0, np.float32)
            return nothing, nothing, nothing
        if length not in self._spread:
            mean, power = np.zeros(count, np.float32), np.zeros(count, np.float32)
            square = self.x**2
            for index in range(length):
                mean += self.x[index * sps : index * sps + count]
                power += square[index * sps : index * sps + count]
            mean /= length
            self._spread[length] = mean, np.sqrt(np.maximum(power - length * mean**2, 1.0))
        mean, spread = self._spread[length]
        shape = (levels - levels.mean()).astype(np.float32)
        size = float(np.sqrt(np.sum(shape**2)))
        total = np.zeros(count, np.float32)
        for index, value in enumerate(shape / size):
            total += value * self.x[index * sps : index * sps + count]
        return total / spread, total / size, mean

    def _hit(self, index: int, levels: Floats, found: tuple[Floats, Floats, Floats]) -> Hit | None:
        match, inner, mean = found
        low, high = self.wave.inner_hz
        if not low <= abs(inner[index]) <= high:
            return None
        shift = 0.0
        if 0 < index < match.size - 1:
            before, here, after = np.abs(match[index - 1 : index + 2]).tolist()
            bend = before - 2 * here + after
            shift = 0.0 if bend >= 0 else float(np.clip(0.5 * (before - after) / bend, -0.5, 0.5))
        spacing = float(inner[index])
        centre = float(mean[index]) - spacing * float(levels.mean())
        return Hit(index + shift, spacing, centre, float(match[index]))

    def hits(self, levels: Floats, least: float = 0.85) -> list[Hit]:
        """Every place that looks like the sync word, either way up."""
        found = self._match(levels)
        size = np.abs(found[0])
        if not size.size or size.max() < least:
            return []
        peaks, _ = signal.find_peaks(np.pad(size, 1), height=least, distance=8 * self.sps)
        out = [self._hit(int(peak) - 1, levels, found) for peak in peaks]
        return [hit for hit in out if hit]

    def fold(
        self, levels: Floats, period: int, least: float = 0.75, *, mixed: bool = False
    ) -> list[Hit]:
        """A sync word too short to stand alone, found because it returns every period symbols."""
        found = self._match(levels)
        samples = period * self.sps
        frames = found[0].size // samples
        if frames < 4:
            return []
        best: tuple[int, int, NDArray[np.intp]] = (0, 0, np.zeros(0, np.intp))
        best_score = 0.0
        for sign in (1, -1):
            near = ndimage.maximum_filter1d(sign * found[0], 3)
            peaks = near[: frames * samples].reshape(frames, samples)
            # In a mixed probe, a weak correlation with a longer, unrelated
            # frame train should not outvote the shorter, stronger sync.
            weights = np.maximum(peaks - least, 0) if mixed else np.where(peaks > least, peaks, 0)
            phase = int(np.argmax(weights.sum(axis=0)))
            rows = np.flatnonzero(peaks[:, phase] > least)
            on_air = int(self.on[phase : frames * samples : samples].sum())
            if mixed and rows.size >= 4:
                # Require the same density within the run itself. A different
                # signal can occupy the rest of the probe.
                rows = max(np.split(rows, np.flatnonzero(np.diff(rows) > 3) + 1), key=len)
                on_air = int(rows[-1] - rows[0] + 1)
            score = float(weights[rows, phase].sum()) if mixed else rows.size
            if rows.size >= max(4, 0.5 * on_air) and score > best_score:
                best = sign, phase, rows
                best_score = score
        sign, phase, rows = best
        out = []
        for row in rows.tolist():
            first = max(0, row * samples + phase - 1)
            top = first + int(np.argmax(sign * found[0][first : first + 3]))
            hit = self._hit(top, levels, found)
            if hit:
                out.append(hit)
        return out

    def read(self, hit: Hit, first: int, count: int) -> Floats | None:
        """Levels of count symbols, the first of them that many symbols after the sync word starts."""
        at = hit.at + self.sps * np.arange(first, first + count)
        if count < 1 or at[0] < 0 or at[-1] > self.x.size - 1:
            return None
        low = at.astype(np.int64)
        part = (at - low).astype(np.float32)
        high = np.minimum(low + 1, self.x.size - 1)
        values = self.x[low] * (1 - part) + self.x[high] * part
        return (values - hit.centre) / hit.inner

    def deviation(self, hits: Iterable[Hit]) -> float:
        """Deviation of the outermost level of 4-level FSK."""
        return float(np.median([3 * abs(hit.inner) for hit in hits]))


def levels_of(text: str) -> Floats:
    """Levels of a sync word given in hexadecimal: 01 is +3, 00 +1, 10 -1, 11 -3."""
    pairs = [int(digit, 16) >> shift & 3 for digit in text for shift in (2, 0)]
    return np.array([1.0, 3.0, -1.0, -3.0])[pairs]


def bits_of_levels(levels: Floats) -> Ints:
    out = np.empty(2 * levels.size, np.int64)
    out[::2] = levels < 0
    out[1::2] = np.abs(levels) > 2
    return out


def soft_bits(levels: Floats) -> Floats:
    """How much each bit looks like 0, from -1 to 1."""
    out = np.empty(2 * levels.size)
    out[::2] = levels
    out[1::2] = 2 - np.abs(levels)
    return np.clip(out, -1, 1)


def number(bits: Ints) -> NDArray[np.int64]:
    """Whole numbers from the last axis, most significant bit first."""
    return bits.astype(np.int64) @ (1 << np.arange(bits.shape[-1] - 1, -1, -1, dtype=np.int64))


def evenly(hits: Sequence[Hit], samples: float, slack: float) -> list[Hit]:
    """The largest group of hits that are whole multiples of samples apart."""
    at = np.array([hit.at for hit in hits])
    best = np.zeros(at.size, bool)
    for one in at[:40]:
        turns = (at - one) / samples
        group = np.abs(turns - np.round(turns)) * samples <= slack
        if group.sum() > best.sum():
            best = group
    return [hit for hit, kept in zip(hits, best, strict=True) if kept]


# ---------------------------------------------------------------- codes


class Code:
    """A short block code, decoded by comparing with every word it has."""

    def __init__(self, rows: Sequence[int]) -> None:
        words = np.zeros(1, np.uint64)
        for row in reversed(rows):
            words = np.concatenate([words, words ^ np.uint64(row)])
        self.words = words

    def nearest(self, received: int) -> tuple[int, int]:
        """The data of the nearest word, and how many bits had to change."""
        apart = np.bitwise_count(self.words ^ np.uint64(received))
        best = int(np.argmin(apart))
        return best, int(apart[best])


def _remainder(value: int, checks: int, polynomial: int) -> int:
    for bit in range(value.bit_length() - 1, checks - 1, -1):
        if value >> bit & 1:
            value ^= polynomial << (bit - checks)
    return value


def _cyclic_rows(data: int, checks: int, polynomial: int) -> list[int]:
    """Rows of a cyclic code with an even parity bit at the end."""
    rows = []
    for bit in range(data - 1, -1, -1):
        word = 1 << (bit + checks) | _remainder(1 << (bit + checks), checks, polynomial)
        rows.append(word << 1 | word.bit_count() & 1)
    return rows


@cache
def golay_24_12() -> Code:
    return Code(_cyclic_rows(12, 11, 0xC75))


@cache
def golay_20_8() -> Code:
    """DMR slot type, TS 102 361-1 table B.11: the Golay code without its first four data bits."""
    return Code(_cyclic_rows(12, 11, 0xC75)[4:])


@cache
def residue_16_7() -> Code:
    """DMR embedded signalling, TS 102 361-1 table B.12."""
    checks = (0x04F, 0x11E, 0x1B7, 0x1E2, 0x1C9, 0x0E5, 0x073)
    return Code([1 << (15 - index) | row for index, row in enumerate(checks)])


@cache
def network_code() -> Code:
    """P25 network identifier, TIA-102.BAAA-A 8.5."""
    return Code(_cyclic_rows(16, 47, 0o6331141367235453))


@cache
def hamming_10_6() -> Code:
    """P25 link data units, TIA-102.BAAA-A table 5-4."""
    return Code([1 << (9 - i) | row for i, row in enumerate((14, 13, 11, 7, 3, 12))])


def crc16(bits: Ints, polynomial: int = 0x1021, start: int = 0) -> int:
    value = start
    for bit in bits.tolist():
        value ^= bit << 15
        value = (value << 1 ^ polynomial if value & 0x8000 else value << 1) & 0xFFFF
    return value


def viterbi(soft: Floats, delays: Sequence[Sequence[int]], memory: int) -> Ints:
    """Decode a rate 1/2 code that starts and ends at zero. soft is (blocks, steps, 2)."""
    blocks, steps, _ = soft.shape
    states = 1 << memory
    new = np.arange(states)
    bit = new & 1
    sources = np.stack([new >> 1, new >> 1 | states >> 1])  # the newest bit is the lowest
    signs = np.empty((2, states, 2))
    for output, taps in enumerate(delays):
        value = np.zeros((2, states), np.int64)
        for delay in taps:
            value ^= bit if delay == 0 else sources >> (delay - 1) & 1
        signs[:, :, output] = 1 - 2 * value
    cost = np.full((blocks, states), -1e9)
    cost[:, 0] = 0
    choice = np.empty((steps, blocks, states), np.int8)
    for step in range(steps):
        ways = cost[:, sources] + np.einsum("bo,kso->bks", soft[:, step], signs)
        choice[step] = ways[:, 1] > ways[:, 0]
        cost = ways.max(axis=1)
    state = np.zeros(blocks, np.int64)
    out = np.empty((blocks, steps), np.int64)
    for step in range(steps - 1, -1, -1):
        out[:, step] = state & 1
        state = sources[choice[step, np.arange(blocks), state], state]
    return out


K5 = ((0, 3, 4), (0, 1, 2, 4))
K3 = ((0, 1, 2), (0, 2))

# ---------------------------------------------------------------- DMR

_RRC_4800 = Waveform(4800, 5, 6000, root_cosine(4800, 0.2), (300, 1300))
DMR = _RRC_4800
# voice sync words; each data sync word is its voice partner upside down (TS 102 361-1 table 9.2)
DMR_SYNCS = {
    "base": ("755FD7DF75F7",),
    "mobile": ("7F7D5DD57DFD",),
    "direct": ("5D577F7757FF", "7DFFD5F55D5F"),
}
HAMMING_ROWS = np.array([9, 13, 15, 14, 7, 10, 5, 11, 12, 6, 3, 8, 4, 2, 1])
HAMMING_COLUMNS = np.array([15, 14, 7, 10, 5, 11, 12, 6, 3, 8, 4, 2, 1])
HAMMING_EMBEDDED = np.array([19, 26, 31, 28, 14, 21, 11, 22, 25, 13, 7, 16, 8, 4, 2, 1])


@dataclass(slots=True)
class DmrReading:
    role: str
    hits: list[Hit]
    votes: int  # code words that agree on the colour code
    tries: int
    kinds: Counter[int]
    voice: int
    slots: int
    private: bool | None
    controls: Counter[tuple[int, int]]  # opcode and maker of blocks that pass their checksum


def _fix(bits: Ints, checks: Ints) -> Ints:
    """Correct one wrong bit in each row, and return the rows that still fail."""
    wrong = np.bitwise_xor.reduce(bits * checks, axis=-1)
    place = np.full(32, -1)
    place[checks] = np.arange(checks.size)
    rows = np.flatnonzero((wrong > 0) & (place[wrong] >= 0))
    bits[rows, place[wrong[rows]]] ^= 1
    return np.bitwise_xor.reduce(bits * checks, axis=-1)


def block_decode(bits: Ints) -> Ints | None:
    """BPTC (196,96) of TS 102 361-1 B.1.1; None if errors are left."""
    grid = bits[np.arange(1, 196) * 181 % 196].reshape(13, 15).copy()
    for _ in range(3):
        columns = grid.T.copy()
        _fix(columns, HAMMING_COLUMNS)
        grid = columns.T.copy()
        if not _fix(grid, HAMMING_ROWS).any():
            break
    if np.bitwise_xor.reduce(grid * HAMMING_ROWS, axis=1).any():
        return None
    if np.bitwise_xor.reduce(grid.T * HAMMING_COLUMNS, axis=1).any():
        return None
    return grid[:9, :11].ravel()[3:]


@cache
def _field() -> tuple[list[int], dict[int, int]]:
    """Powers and logarithms in GF(256) of TS 102 361-1 B.3.6."""
    powers = [1]
    for _ in range(254):
        following = powers[-1] << 1
        powers.append(following ^ 0x11D if following > 255 else following)
    return powers, {value: index for index, value in enumerate(powers)}


def _header_control(info: Ints) -> Ints | None:
    """The nine bytes of link control in a voice header, if the Reed-Solomon check passes."""
    data = number(info.reshape(12, 8))
    data[9:] ^= 0x96
    powers, logs = _field()
    for root in (1, 2, 3):
        total = 0
        for index, value in enumerate(data.tolist()):
            if value:
                total ^= powers[(logs[value] + root * (11 - index)) % 255]
        if total:
            return None
    return data[:9]


def _embedded_control(parts: list[Ints]) -> Ints | None:
    """Link control spread over four bursts, TS 102 361-1 B.2.1."""
    grid = np.concatenate(parts).reshape(16, 8).T.copy()
    if _fix(grid[:7], HAMMING_EMBEDDED).any() or (grid.sum(axis=0) % 2).any():
        return None
    data = np.concatenate([grid[:2, :11].ravel(), grid[2:7, :10].ravel()])
    control = number(data.reshape(9, 8))
    return control if control.sum() % 31 == number(grid[2:7, 10]) else None


def _is_private(control: Ints) -> bool | None:
    """The privacy bit in the service options of a group or unit call (TS 102 361-2 7.2.1)."""
    if control[0] & 0x3F not in (0, 3) or control[1] != 0:
        return None
    return bool(control[2] & 0x40)


def _dmr_as(symbols: Symbols, role: str, hits: list[Hit], sign: int) -> DmrReading:
    """Read every burst on the footing that the signal is this way up."""
    colours: Counter[int] = Counter()
    kinds: Counter[int] = Counter()
    controls: Counter[tuple[int, int]] = Counter()
    private: list[bool | None] = []
    busy: set[int] = set()
    tries = voice = 0
    for hit in hits:
        speech = (hit.inner > 0) == (sign > 0)
        level = hit.as_level(sign)
        slot = round((hit.at - hits[0].at) / (144 * symbols.sps)) % 2
        if speech:
            voice += 1
            busy.add(slot)
            parts = []
            for step in range(1, 6):
                middle = symbols.read(level, 288 * step, 24)
                if middle is None:
                    break
                bits = bits_of_levels(middle)
                word, apart = residue_16_7().nearest(int(number(np.append(bits[:8], bits[40:]))))
                tries += 1
                if apart <= 1:
                    colours[word >> 3] += 1
                if step < 5:
                    parts.append(bits[8:40])
            control = _embedded_control(parts) if len(parts) == 4 else None
            if control is not None:
                private.append(_is_private(control))
            continue
        burst = symbols.read(level, -54, 132)
        if burst is None:
            continue
        bits = bits_of_levels(burst)
        word, apart = golay_20_8().nearest(int(number(np.append(bits[98:108], bits[156:166]))))
        tries += 1
        if apart > 2:
            continue
        colours[word >> 4] += 1
        kind = word & 15
        kinds[kind] += 1
        if kind != 9:
            busy.add(slot)
        if kind not in (1, 3) or sum(controls.values()) > 60:
            continue
        info = block_decode(np.append(bits[:98], bits[166:]))
        if info is None:
            continue
        if kind == 1:
            header = _header_control(info)
            if header is not None:
                private.append(_is_private(header))
        elif crc16(info[:80]) ^ 0xFFFF ^ 0xA5A5 == number(info[80:]):
            controls[int(number(info[2:8])), int(number(info[8:16]))] += 1
    known = [value for value in private if value is not None]
    if kinds[0]:  # a header that exists only to carry the settings of a cipher
        known.append(True)
    return DmrReading(
        role=role,
        hits=hits,
        votes=colours.most_common(1)[0][1] if colours else 0,
        tries=tries,
        kinds=kinds,
        voice=voice,
        slots=len(busy),
        private=any(known) if known else None,
        controls=controls,
    )


def read_dmr(bank: Bank) -> DmrReading | None:
    symbols = bank.symbols(DMR)
    best: tuple[str, list[Hit]] = ("", [])
    for role, words in DMR_SYNCS.items():
        # a direct mode radio keeps to one slot, so its two sync words are not mixed
        for word in words:
            levels = levels_of(word)
            peaks = symbols.hits(levels, 0.8)
            hits = evenly(peaks, 144 * symbols.sps, 1.0 * symbols.sps)
            if len(hits) < 3:
                # An isolated beacon must match all 24 dibits. Allow up to three
                # wrong symbols only with another sync on the 30 ms slot grid.
                exact, close = [], []
                for hit in peaks:
                    if not 450 < abs(hit.inner) < 850 or abs(hit.match) < 0.85:
                        continue
                    values = symbols.read(hit, 0, 24)
                    if values is None:
                        continue
                    errors = np.count_nonzero((values * np.sign(levels)) < 2)
                    if errors == 0:
                        exact.append(hit)
                    if errors <= 3:
                        close.append(hit)
                grid = evenly(close, 144 * symbols.sps, symbols.sps)
                hits = grid if len(grid) >= 2 else exact[:1]
            if len(hits) > len(best[1]):
                best = role, hits
    if not best[1]:
        return None
    readings = [_dmr_as(symbols, *best, sign) for sign in (1, -1)]
    return max(readings, key=lambda reading: reading.votes)


# TS 102 361-4 table B.1: only a control channel announces itself with Aloha or a broadcast
ALOHA, BROADCAST = 0x19, 0x28


def tier3_blocks(reading: DmrReading) -> int:
    return reading.controls[ALOHA, 0] + reading.controls[BROADCAST, 0]


@dataclass(frozen=True, slots=True)
class Reading:
    evidence: Evidence
    hits: list[Hit]
    wave: Waveform


def _dmr(bank: Bank) -> tuple[Reading, ...] | None:
    reading = read_dmr(bank)
    if reading is None:
        return None
    if tier3_blocks(reading) >= 2:
        return ()
    data = sum(reading.kinds[kind] for kind in (6, 7, 8, 10))
    if reading.voice and data:
        carries = "mixed"
    elif reading.voice or reading.kinds[1] or reading.kinds[2]:
        carries = "voice"
    elif data:
        carries = "data"
    else:
        carries = "control" if reading.kinds[3] else "idle"
    # A random word passes the slot check one time in 20 and the embedded check one time in 30, and
    # then agrees on the colour code one time in 16. Five that agree happen by chance about once
    # in 10^11 tries.
    decoded = reading.votes >= 5 and reading.votes >= 0.4 * reading.tries
    facts: dict[str, float | str | bool] = {
        "symbol_rate": 4800,
        "deviation": bank.symbols(DMR).deviation(reading.hits),
        "role": reading.role,
        "syncs": len(reading.hits),
    }
    if decoded:
        facts["carries"] = carries
        facts["slots"] = max(1, reading.slots)
        if reading.private is not None:
            facts["encrypted"] = reading.private
    count, needed = (reading.votes, 5) if decoded else (len(reading.hits), 3)
    return (_reading(DMR, reading.hits, "dmr", decoded, count, needed, facts),)


def _reading(
    wave: Waveform,
    hits: list[Hit],
    name: str,
    decoded: bool,
    count: int,
    needed: int,
    facts: dict[str, float | str | bool],
) -> Reading:
    certainty = Certainty.DECODED if decoded else Certainty.MEASURED
    return Reading(Evidence(name, certainty, score_count(count, needed), facts), hits, wave)


# ---------------------------------------------------------------- P25

P25 = Waveform(4800, 5, 6000, one_symbol(4800), (400, 900))
P25_SYNC = "5575F5FF77FF"
P25_UNITS = (0, 3, 5, 7, 10, 12, 15)
P25_CONTROL = 7


def data_symbols(first: int, count: int) -> tuple[Ints, int]:
    """Where data symbols are, counted from the sync word: every 36th symbol is a status symbol."""
    index = np.arange(first, first + count)
    at = index + index // 35
    return at - at[0], int(at[0])


@dataclass(slots=True)
class P25Reading:
    hits: list[Hit]  # every sync word
    units: list[tuple[Hit, int]]  # those whose network identifier decodes, with the unit's kind


def read_p25(bank: Bank, *, allow_single: bool = False) -> P25Reading | None:
    symbols = bank.symbols(P25)
    hits = symbols.hits(levels_of(P25_SYNC), 0.82)
    if not hits or (len(hits) < 2 and not allow_single):
        return None
    best: list[tuple[Hit, int]] = []
    for sign in (1, -1):
        found: dict[int, list[tuple[Hit, int]]] = {}
        for hit in hits:
            if hit.inner * sign < 0:
                continue
            words = symbols.read(hit, 24, 33)
            if words is None:
                continue
            word = number(bits_of_levels(np.delete(words, 11)).reshape(2, 32))
            value, apart = network_code().nearest(int(word[0]) << 32 | int(word[1]))
            # within 6 bits a random word passes one time in two million
            if apart <= 6 and value & 15 in P25_UNITS:
                found.setdefault(value >> 4, []).append((hit, value & 15))
        best = max([best, *found.values()], key=len)
    return P25Reading(hits, best)


def _p25_cipher(symbols: Symbols, units: list[tuple[Hit, int]]) -> bool | None:
    """The algorithm in LDU2: hexadecimal words 13 and 14 of the encryption sync."""
    seen: Counter[int] = Counter()
    at, first = data_symbols(56 + 420, 10)
    for hit, unit in units:
        levels = symbols.read(hit, first, int(at[-1]) + 1) if unit == 10 else None
        if levels is None:
            continue
        pair = [hamming_10_6().nearest(int(n)) for n in number(
            bits_of_levels(levels[at]).reshape(2, 10)
        )]  # fmt: skip
        if all(apart <= 1 for _, apart in pair):
            seen[pair[0][0] << 2 | pair[1][0] >> 4] += 1
    if not seen or seen.most_common(1)[0][1] < 2:
        return None
    return seen.most_common(1)[0][0] != 0x80


def _p25_1(bank: Bank) -> tuple[Reading, ...] | None:
    reading = read_p25(bank)
    if reading is None:
        return None
    kinds = Counter(unit for _, unit in reading.units)
    decoded = len(reading.units) >= 2
    # A plain 2-level signal imitates this sync word now and then. A unit always fills whole blocks
    # of 36 symbols, which chance hits do not respect.
    clear = [hit for hit in reading.hits if abs(hit.match) >= 0.9]
    if not decoded and len(evenly(clear, 36 * P25.sps, 0.8 * P25.sps)) < 3:
        return None
    if kinds[P25_CONTROL] > 0.5 * len(reading.units):
        return ()
    symbols = bank.symbols(P25)
    facts: dict[str, float | str | bool] = {
        "symbol_rate": 4800,
        "deviation": symbols.deviation(reading.hits),
    }
    if decoded:
        voice = kinds[5] + kinds[10] + kinds[0]
        facts["carries"] = "mixed" if voice and kinds[12] else "voice" if voice else "data"
        cipher = _p25_cipher(symbols, reading.units)
        if cipher is not None:
            facts["encrypted"] = cipher
    count, needed = (len(reading.units), 2) if decoded else (len(reading.hits), 3)
    grid = (
        [hit for hit, _ in reading.units] if decoded else evenly(clear, 36 * P25.sps, 0.8 * P25.sps)
    )
    return (_reading(P25, grid, "p25-1", decoded, count, needed, facts),)


# A phase difference over one symbol of H-DQPSK is a 4-level signal: 45 degrees is 750 Hz.
P25_TWO = Waveform(6000, 4, 5600, one_symbol(6000), (450, 1000))
P25_TWO_SYNC = "575D57F7FF"


def _p25_2(bank: Bank) -> tuple[Reading, ...] | None:
    symbols = bank.symbols(P25_TWO)
    slot = 180 * symbols.sps
    hits = evenly(symbols.hits(levels_of(P25_TWO_SYNC), 0.8), slot, symbols.sps)
    if len(hits) < 4:
        return None
    # two slots in every four carry the sync word, next to each other
    phases = Counter(round((hit.at - hits[0].at) / slot) % 4 for hit in hits)
    (one, first), *rest = phases.most_common(2)
    if not rest or (one - rest[0][0]) % 4 not in (1, 3) or min(first, rest[0][1]) < 2:
        return None
    if first + rest[0][1] < 0.8 * len(hits):
        return None
    facts: dict[str, float | str | bool] = {"symbol_rate": 6000, "role": "base"}
    return (_reading(P25_TWO, hits, "p25-2", False, len(hits), 4, facts),)


# ---------------------------------------------------------------- YSF

YSF_SYNC = "D471C9634D"


def _ysf(bank: Bank) -> tuple[Reading, ...] | None:
    symbols = bank.symbols(_RRC_4800)
    hits = evenly(symbols.hits(levels_of(YSF_SYNC), 0.82), 480 * symbols.sps, symbols.sps)
    if len(hits) < 2:
        return None
    blocks = [block for hit in hits if (block := symbols.read(hit, 20, 100)) is not None]
    kinds: Counter[str] = Counter()
    if blocks:
        soft = np.stack([soft_bits(b).reshape(5, 20, 2).transpose(1, 0, 2) for b in blocks])
        for bits in viterbi(soft.reshape(len(blocks), 100, 2), K5, 4)[:, :96]:
            words = [golay_24_12().nearest(int(word)) for word in number(bits.reshape(4, 24))]
            data = np.concatenate(
                [[value >> i & 1 for i in range(11, -1, -1)] for value, _ in words]
            )
            if max(apart for _, apart in words) > 3 or crc16(data[:32]) ^ 0xFFFF != number(
                data[32:]
            ):
                continue
            # header and end frames say nothing of the content until a call frame does
            kinds["data" if number(data[22:24]) == 1 else "voice"] += 1
    passed = sum(kinds.values())
    if passed < 2 and len(hits) < 3:
        return None
    facts: dict[str, float | str | bool] = {
        "symbol_rate": 4800,
        "deviation": symbols.deviation(hits),
    }
    if passed >= 2:
        facts["carries"] = kinds.most_common(1)[0][0]
    count, needed = (passed, 2) if passed >= 2 else (len(hits), 3)
    return (_reading(_RRC_4800, hits, "ysf", passed >= 2, count, needed, facts),)


# ---------------------------------------------------------------- D-STAR

DSTAR = Waveform(4800, 5, 4000, low_pass(3600), (700, 1700))
DSTAR_DATA = np.array([2.0 * int(bit) - 1 for bit in "101010101011010001101000"])
DSTAR_START = np.array([2.0 * int(bit) - 1 for bit in "10" * 8 + "111011001010000"])


@cache
def _dstar_order() -> tuple[Ints, Floats]:
    """Where each coded bit of a header is sent, and the scrambler as signs."""
    rows = [np.arange(row, 660, 24) for row in range(24)]
    state, signs = [1] * 7, []
    for _ in range(660):
        value = state[6] ^ state[3]
        signs.append(1 - 2 * value)
        state = [value, *state[:6]]
    return np.concatenate(rows), np.array(signs, float)


def _dstar_header(symbols: Symbols, hit: Hit) -> Ints | None:
    """The 39 bytes of a header that passes its checksum, low bit of each byte first."""
    levels = symbols.read(hit, 31, 660)
    if levels is None:
        return None
    order, signs = _dstar_order()
    soft = np.empty(660)
    soft[order] = -np.clip(levels, -1.5, 1.5) * signs
    bits = viterbi(soft.reshape(1, 330, 2), K3, 2)[0, :328]
    # taken low bit first, the reflected checksum is the plain one
    return bits[:312] if crc16(bits[:312], start=0xFFFF) ^ 0xFFFF == number(bits[312:]) else None


def _dstar(bank: Bank) -> tuple[Reading, ...] | None:
    symbols = bank.symbols(DSTAR)
    alike = symbols.hits(DSTAR_DATA, 0.72)
    frames = evenly(alike, 2016 * symbols.sps, symbols.sps)
    facts: dict[str, float | str | bool] = {"symbol_rate": 4800}
    # A 16-bit checksum is weak alone. It is tried only where the signal looks like the start of a
    # transmission and has a data sync word exactly where the first frame should end.
    for start in symbols.hits(DSTAR_START, 0.72):
        first = start.at + (31 + 660 + 72) * symbols.sps
        followed = [
            frame
            for frame in frames
            if abs(frame.at - first) <= symbols.sps and frame.inner * start.inner > 0
        ]
        header = _dstar_header(symbols, start) if followed else None
        if header is not None:
            facts["deviation"] = float(np.median([abs(hit.inner) for hit in [start, *frames]]))
            facts["carries"] = "data" if header[7] else "voice"
            return (_reading(DSTAR, [start, *frames], "dstar", True, 1 + len(frames), 2, facts),)
    # the sync word is mostly 1010..., so a steady tone looks like it everywhere
    if len(frames) < max(3, 0.2 * len(alike)):
        return None
    facts["deviation"] = float(np.median([abs(hit.inner) for hit in frames]))
    return (_reading(DSTAR, frames, "dstar", False, len(frames), 3, facts),)


# ---------------------------------------------------------------- M17

M17 = Waveform(4800, 5, 6500, root_cosine(4800, 0.5), (500, 1200))
M17_STREAM = "FF5D"
M17_RANDOM = (
    "D6B5E23082FF8462BA4E9690D898DD5D0CC85243911DF86E682F35DA14EACD76198DD580D133871357182D2978C3"
)


@cache
def _m17_order() -> tuple[Ints, Ints]:
    x = np.arange(368)
    mask = np.array([int(digit, 16) >> shift & 1 for digit in M17_RANDOM for shift in (3, 2, 1, 0)])
    return (45 * x + 92 * x * x) % 368, mask


def _m17(bank: Bank) -> tuple[Reading, ...] | None:
    symbols = bank.symbols(M17)
    # the link setup sync word is the stream one upside down, so fold keeps the commoner of the two
    hits = symbols.fold(levels_of(M17_STREAM), 192, mixed=bank.mixed)
    order, mask = _m17_order()
    chunks: dict[int, Counter[int]] = {}
    verified: list[Hit] = []
    counts: list[tuple[int, int]] = []
    for hit in hits:
        levels = symbols.read(hit, 8, 184)
        if levels is None:
            continue
        bits = (bits_of_levels(levels) ^ mask)[order[:96]]
        words = [golay_24_12().nearest(int(word)) for word in number(bits.reshape(4, 24))]
        if max(apart for _, apart in words) > 3:
            continue
        value = 0
        for word, _ in words:
            value = value << 12 | word
        place = value >> 5 & 7
        if place > 5:
            continue
        counts.append((round((hit.at - hits[0].at) / (192 * symbols.sps)), place))
        chunks.setdefault(place, Counter())[value >> 8] += 1
        verified.append(hit)
    # A random frame passes four Golay checks one time in 80. The counter must then keep step too.
    steps = Counter((place - frame) % 6 for frame, place in counts)
    in_step = steps.most_common(1)[0][1] if steps else 0
    if len(hits) < 4 or in_step < max(5, 0.4 * len(hits)):
        return None
    facts: dict[str, float | str | bool] = {
        "symbol_rate": 4800,
        "deviation": symbols.deviation(hits),
    }
    if len(chunks) == 6:
        setup = np.array(
            [
                chunks[place].most_common(1)[0][0] >> bit & 1
                for place in range(6)
                for bit in range(39, -1, -1)
            ]
        )
        if crc16(setup, 0x5935, 0xFFFF) == 0:
            kind = int(number(setup[96:112]))
            facts["encrypted"] = kind >> 3 & 3 != 0
            content = {1: "data", 2: "voice", 3: "mixed"}.get(kind >> 1 & 3)
            if content:
                facts["carries"] = content
    return (_reading(M17, verified, "m17", True, in_step, 5, facts),)


# ---------------------------------------------------------------- NXDN and dPMR

NARROW = Waveform(2400, 10, 3200, root_cosine_flat(2400), (200, 550))
NXDN_WIDE = Waveform(4800, 5, 6000, root_cosine_flat(4800), (500, 1200))
NXDN_SYNC = "CDF59"


@cache
def _nxdn_signs() -> Floats:
    """The scrambler for the eight symbols of link information."""
    state, signs = [0, 0, 1, 0, 0, 1, 1, 1, 0], []
    for _ in range(8):
        signs.append(1 - 2 * state[0])
        state = [*state[1:], state[0] ^ state[4]]
    return np.array(signs, float)


def _nxdn(bank: Bank, *, wave: Waveform) -> tuple[Reading, ...] | None:
    symbols = bank.symbols(wave)
    hits = symbols.fold(levels_of(NXDN_SYNC), 192, mixed=bank.mixed)
    links: Counter[int] = Counter()
    verified: list[Hit] = []
    for hit in hits:
        levels = symbols.read(hit, 10, 8)
        # link information uses only the outer levels, and the last bit is a parity bit
        if levels is None or np.abs(levels).min() < 1.6:
            continue
        bits = (levels * _nxdn_signs() < 0).astype(np.int64)
        if bits[:4].sum() % 2 == bits[7]:
            links[int(number(bits[:7]))] += 1
            verified.append(hit)
    good = sum(links.values())
    if good < max(4, 0.4 * len(hits)):
        return None
    facts: dict[str, float | str | bool] = {
        "symbol_rate": wave.baud,
        "deviation": symbols.deviation(hits),
    }
    link, seen = links.most_common(1)[0]
    if seen >= 0.5 * good:
        channel, use, steal = link >> 5, link >> 3 & 3, link >> 1 & 3
        if channel == 0:
            facts["carries"] = "control"
        elif use == 1:
            facts["carries"] = "data"
        elif use < 3 and steal:
            facts["carries"] = "voice"
        facts["role"] = "base" if link & 1 else "mobile"
    return (_reading(wave, verified, "nxdn", False, good, 4, facts),)


DPMR_SYNC = "5FF77D"


def _dpmr(bank: Bank) -> tuple[Reading, ...] | None:
    symbols = bank.symbols(NARROW)
    hits = symbols.fold(levels_of(DPMR_SYNC), 384, mixed=bank.mixed)
    starts = hits
    if bank.mixed:
        # The code lies halfway between syncs. Beyond the last sync the
        # next transmission may already have started. Prefer complete pairs
        # when there are enough, even if a chance match follows the change.
        pairs = [
            (a, b) for a, b in pairwise(hits) if abs(b.at - a.at - 384 * symbols.sps) <= symbols.sps
        ]
        if len(pairs) >= 3:
            starts = [a for a, _ in pairs]
            hits = [hit for hit in hits if pairs[0][0].at <= hit.at <= pairs[-1][1].at]
    codes = [code for hit in starts if (code := symbols.read(hit, 192, 12)) is not None]
    if len(hits) < 4 or len(codes) < 3:
        return None
    # The frames between carry a channel code instead: the same outer levels every time.
    signs = np.sign(np.stack(codes))
    steady = np.abs(signs.mean(axis=0)).mean()
    if steady < 0.8 or np.median(np.abs(np.stack(codes))) < 2.2:
        return None
    facts: dict[str, float | str | bool] = {
        "symbol_rate": 2400,
        "deviation": symbols.deviation(hits),
    }
    return (_reading(NARROW, hits, "dpmr", False, len(hits), 4, facts),)


# ---------------------------------------------------------------- no sync word known


def _clusters(values: Floats, levels: int) -> tuple[float, float, Ints]:
    """How far samples lie from evenly spaced levels, in level units; spacing; nearest levels."""
    edge = 50 / levels
    low, high = np.percentile(values, [edge, 100 - edge])
    unit = max(1e-6, float(high - low) / (2 * levels - 2))
    scaled = (values - (low + high) / 2) / unit
    nearest = np.clip(2 * np.round((scaled + levels - 1) / 2) - levels + 1, 1 - levels, levels - 1)
    return float(np.sqrt(np.mean((scaled - nearest) ** 2))), unit, nearest.astype(np.int64)


def _plain(
    symbols: Symbols, levels: int, inner_hz: tuple[float, float]
) -> tuple[float, float] | None:
    """Quality and spacing of an unknown signal that holds this many levels at this symbol rate."""
    sps = symbols.sps
    size = symbols.wave.rate  # one second
    if symbols.x.size < size // 2:
        return None
    running = np.append(0, np.cumsum(symbols.on))
    starts = np.arange(0, max(1, symbols.x.size - size), max(1, size // 4))
    busy = running[np.minimum(starts + size, symbols.x.size)] - running[starts]
    start = int(starts[np.argmax(busy)])
    part = symbols.x[start : start + size]
    if busy.max() < 0.95 * part.size:
        return None
    tried = [_clusters(part[phase::sps], levels) for phase in range(sps)]
    best = int(np.argmin([error for error, _, _ in tried]))
    error, unit, nearest = tried[best]
    between = max(tried[(best + sps // 2 + extra) % sps][0] for extra in (0, 1))
    if error > 0.36 or between < 1.35 * error or not inner_hz[0] <= unit <= inner_hz[1]:
        return None
    share = np.unique_counts(nearest).counts / nearest.size
    if share.size != levels or share.min() < 0.6 / levels or share.max() > 1.5 / levels:
        return None
    centred = nearest - nearest.mean()
    power = float(np.mean(centred**2))
    alike = [abs(float(np.mean(centred[lag:] * centred[:-lag]))) / power for lag in range(1, 9)]
    # coded speech is as good as random; idle patterns, tones and slower signals repeat themselves
    return None if max(alike) > 0.2 else (error, unit)


def _unknown(bank: Bank) -> tuple[Evidence, ...] | None:
    for wave, levels, inner_hz in (
        (_RRC_4800, 4, (300.0, 1300.0)),
        (P25_TWO, 4, (450.0, 1000.0)),
        (NARROW, 4, (200.0, 600.0)),
        (DSTAR, 2, (900.0, 1500.0)),
    ):
        found = _plain(bank.symbols(wave), levels, inner_hz)
        if found:
            error, unit = found
            facts: dict[str, float | str | bool] = {
                "symbol_rate": wave.baud,
                "deviation": (levels - 1) * unit,
            }
            score = float(np.clip((0.36 - error) / 0.3, 0.05, 1.0))
            return (Evidence("digital-voice", Certainty.MEASURED, score, facts),)
    return None


SYNC_READERS: dict[str, Callable[[Bank], tuple[Reading, ...] | None]] = {
    "dmr": _dmr,
    "p25-1": _p25_1,
    "ysf": _ysf,
    "dstar": _dstar,
    "m17": _m17,
    "nxdn48": partial(_nxdn, wave=NARROW),
    "nxdn96": partial(_nxdn, wave=NXDN_WIDE),
    "dpmr": _dpmr,
    "p25-2": _p25_2,
}


def wants_narrow(candidate: Candidate) -> bool:
    """Anything that could be one 6.25 or 12.5 kHz channel, long enough to hold a few frames."""
    return (
        2500 <= candidate.width_hz <= 18_000 and candidate.snr_db >= 3 and candidate.on_air_s >= 0.1
    )


FACTS = {
    "symbol_rate": Fact("Bd", 2000, 10_000),
    "deviation": Fact("Hz", 100, 6000),
    "syncs": Fact("", 1, 1000),
    "slots": Fact("", 1, 2),
    "role": Fact(words=frozenset({"base", "mobile", "direct"})),
}


class DigitalVoice:
    """One detector for all these modes, because "none of them" is a finding too."""

    name = "fourfsk"
    version = 2
    scope = "channel"
    types = ("dmr", "dpmr", "nxdn", "p25-1", "p25-2", "ysf", "dstar", "m17", "digital-voice")
    needs = ()
    facts = FACTS

    def wants(self, candidate: Candidate) -> bool:
        return (
            2500 <= candidate.width_hz <= 18_000
            and candidate.snr_db >= 3
            and candidate.on_air_s >= 0.025
        )

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        bank = Bank(subject)
        if bank.iq.size < 0.025 * bank.rate:
            return ()
        if not wants_narrow(subject.candidate) or bank.iq.size < 0.1 * bank.rate:
            return tuple(match.evidence for match in _dmr(bank) or ())
        for reader in SYNC_READERS.values():
            found = reader(bank)
            # an empty answer means recognised, but a control channel: detectors/trunking.py names it
            if found is not None:
                return tuple(match.evidence for match in found)
        return _unknown(bank) or ()


DETECTORS = (DigitalVoice(),)
