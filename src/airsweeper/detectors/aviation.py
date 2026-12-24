"""Aviation signals: ACARS, VDL Mode 2, VOR, ILS, DME and UAT.

Standards: ICAO Annex 10 volume I (VOR 3.3.5, ILS 3.1.3.5 and 3.1.5.5, DME 3.5.4), ICAO Annex 10
volume III chapter 12 (UAT), ETSI EN 301 841-1 (VDL Mode 2) and ARINC 618 (ACARS). The bit order of
ACARS and the header code and scrambler of VDL Mode 2 were read as facts from the open decoders
acarsdec and dumpvdl2.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage, signal

from airsweeper.channel import Channel
from airsweeper.detectors.amateur import MORSE
from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import Candidate, Certainty, Evidence, Fact, Span, score_count, score_db
from airsweeper.survey import Survey

type Complex = NDArray[np.complex64]
type Bits = NDArray[np.uint8]


def _usable_hz(survey: Survey) -> tuple[float, float]:
    part = survey.freqs[survey.usable]
    return float(part[0]), float(part[-1])


def _found(survey: Survey, centre_hz: float, width_hz: float, snr: float, duty: float) -> Candidate:
    """A candidate for something that the burst map cannot show as one patch."""
    low, high = round(centre_hz - width_hz / 2), round(centre_hz + width_hz / 2)
    peak = float(survey.max_db[survey.index(low) : survey.index(high) + 1].max())
    return Candidate(
        id=-1,
        low_hz=low,
        high_hz=high,
        centre_hz=round(centre_hz),
        snr_db=10 * float(np.log10(max(snr, 1e-3))),
        peak_db=peak,
        duty=min(1.0, duty),
        spans=(Span(0.0, survey.seconds),),
        origin="detector",
    )


def _peaks(score: NDArray[np.floating], least: float, apart: int, most: int) -> list[int]:
    """The highest places of score above least, no two closer than apart, in order of time."""
    if score.size == 0:
        return []
    places, _ = signal.find_peaks(np.concatenate([[0], score, [0]]), height=least, distance=apart)
    places = places - 1
    best = places[np.argsort(score[places])[::-1][:most]]
    return sorted(best.tolist())


# ACARS --------------------------------------------------------------------------------------------

ACARS_BAUD = 2400
ACARS_SPS = 8
ACARS_RATE = ACARS_BAUD * ACARS_SPS
ACARS_START = (0xFF, 0xFF, 0xAB, 0x2A, 0x16, 0x16, 0x01)  # end of the pre-key, + * SYN SYN SOH
ACARS_ENDS = (0x83, 0x97)  # ETX and ETB with their parity bits
ACARS_SHORTEST = 13  # mode, address, acknowledgement, label, block and the end mark
ACARS_LONGEST = 240


def _reflected_crc(data: Iterable[int], start: int) -> int:
    value = start
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0x8408 if value & 1 else value >> 1
    return value


def _acars_reference() -> tuple[Complex, int]:
    """The start of a message with the 1,800 Hz middle of the two tones moved to 0 Hz."""
    bits = np.unpackbits(np.array(ACARS_START, np.uint8), bitorder="little")
    turn = np.where(bits[1:] == bits[:-1], 0.25, -0.25)
    turns = np.concatenate([[0], np.cumsum(np.repeat(turn / ACARS_SPS, ACARS_SPS))])
    # with this phase the value at the end of a bit is the bit itself, times a quarter turn a bit
    first = 1.0 if bits[0] else -1.0
    return (first * np.exp(2j * np.pi * turns)).astype(np.complex64), bits.size


class Acars:
    """Bursts of 2,400 bit/s on a pair of audio tones on an AM carrier, proved by parity and
    checksum.
    """

    name = "acars"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("acars",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "messages": Fact(low=0, high=100_000),
        "starts": Fact(low=0, high=100_000),
        "depth": Fact(unit="%", low=0, high=150),
    }

    # chance that 56 bits of noise look this much like the start is about 1 in 10^11 for each place
    SURE = 0.62
    TRY = 0.5

    def wants(self, candidate: Candidate) -> bool:
        return 1500 <= candidate.width_hz <= 16_000 and candidate.longest_s > 0.06

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        reference, known = _acars_reference()
        audio = signal.resample_poly(subject.envelope, *_ratio(ACARS_RATE, subject.rate_hz))
        if audio.size < 2 * reference.size:
            return
        audio -= ndimage.uniform_filter1d(audio, ACARS_RATE // 100)  # the carrier
        n = np.arange(audio.size)
        base = (audio * np.exp(-2j * np.pi * (1800 / ACARS_RATE * n % 1.0))).astype(np.complex64)
        base = signal.oaconvolve(base, signal.firwin(65, 1700, fs=ACARS_RATE), mode="same")
        match = signal.oaconvolve(base, np.conj(reference[::-1]), mode="valid")
        power = signal.oaconvolve(np.abs(base) ** 2, np.ones(reference.size), mode="valid")
        floor = 1e-3 * float(np.mean(np.abs(base) ** 2)) * reference.size + 1e-20
        score = np.abs(match) / np.sqrt(np.maximum(power, floor) * reference.size)
        texts, depths, sure, best = [], [], 0, 0.0
        for place in _peaks(score, self.TRY, ACARS_RATE // 20, 60):
            text = _acars_text(base, place, float(np.angle(match[place])), known)
            if text is not None:
                texts.append(text)
            if text is not None or score[place] > self.SURE:
                sure += 1
                best = max(best, float(score[place]))
                carrier = float(
                    np.median(subject.envelope[_same_place(place, reference.size, subject)])
                )
                depths.append(200 * abs(match[place]) / reference.size / max(carrier, 1e-12))
        if not sure:
            return
        facts = {
            "messages": len(texts),
            "starts": sure,
            "depth": round(float(np.median(depths)), 1),
            "carries": "data",
        }
        if texts:
            # every character has a parity bit too, so one message that passes is already proof
            yield Evidence(
                "acars", Certainty.DECODED, score_count(len(texts), 1), facts, content=tuple(texts)
            )
        else:
            yield Evidence("acars", Certainty.MEASURED, score_db(20 * np.log10(best / 0.5)), facts)


def _ratio(to_hz: float, from_hz: float) -> tuple[int, int]:
    ratio = Fraction(to_hz / from_hz).limit_denominator(2000)
    return ratio.numerator, ratio.denominator


def _same_place(place: int, size: int, channel: Channel) -> slice:
    scale = channel.rate_hz / ACARS_RATE
    return slice(int(place * scale), int((place + size) * scale) + 1)


def _acars_text(base: Complex, place: int, phase: float, known: int) -> str | None:
    """The characters after the start mark, if every parity bit and the checksum are right."""
    size = 8 * (ACARS_LONGEST + 3)
    first = place + (known - 1) * ACARS_SPS  # where the last known bit ends
    part = base[max(0, first - ACARS_SPS) : first + (size + 1) * ACARS_SPS]
    # a bit shows over the two bit times around its end, as half a wave
    wave = np.cos(np.pi * np.arange(-ACARS_SPS, ACARS_SPS + 1) / (2 * ACARS_SPS))
    soft = np.convolve(part, wave, mode="same")[2 * ACARS_SPS :: ACARS_SPS]
    quarter = np.exp(-0.5j * np.pi * (np.arange(1, soft.size + 1) + known - 1))
    soft = soft * quarter * np.exp(-1j * phase)
    for start in range(0, soft.size, 24):  # the phase may creep over a long message
        block = soft[start : start + 24]
        creep = np.angle(np.sum(block * np.sign(block.real)))
        soft[start:] *= np.exp(-1j * creep)
    bits = (soft.real > 0).astype(np.uint8)
    data = np.packbits(bits[: bits.size // 8 * 8], bitorder="little").tolist()
    for end, byte in enumerate(data[: ACARS_LONGEST + 1]):
        if byte.bit_count() % 2 == 0:
            return None
        if byte in ACARS_ENDS and end + 1 >= ACARS_SHORTEST:
            if len(data) < end + 3 or _reflected_crc(data[: end + 3], 0) != 0:
                return None
            letters = "".join(chr(c & 0x7F) for c in data[: end + 1])
            return "".join(c if c.isprintable() else " " for c in letters).strip()
    return None


# Reed-Solomon code of VDL Mode 2 and UAT ----------------------------------------------------------


def _field() -> tuple[list[int], list[int]]:
    exp, log = [1] * 512, [0] * 256
    for power in range(1, 512):
        value = exp[power - 1] << 1
        exp[power] = value ^ 0x187 if value & 0x100 else value
    for power in range(255):
        log[exp[power]] = power
    return exp, log


_EXP, _LOG = _field()
_FIRST_ROOT = 120


def _mul(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _at(poly: list[int], power: int) -> int:
    """The value of a polynomial, lowest term first, at a power of the field's generator."""
    total = 0
    for i, c in enumerate(poly):
        if c:
            total ^= _EXP[(_LOG[c] + i * power) % 255]
    return total


def rs_correct(block: bytes, checks: int, lost: tuple[int, ...] = ()) -> bytes | None:
    """The block with its errors put right, or None. lost lists places known to be wrong."""
    word = list(block)
    size = len(word)

    def syndromes() -> list[int]:
        backwards = word[::-1]
        return [_at(backwards, _FIRST_ROOT + i) for i in range(checks)]

    found = syndromes()
    if not any(found):
        return bytes(word)
    locator = [1]
    for place in lost:
        root = _EXP[size - 1 - place]
        locator = [a ^ _mul(root, b) for a, b in zip([*locator, 0], [0, *locator], strict=True)]
    before, length = list(locator), len(lost)
    for step in range(len(lost), checks):  # Berlekamp and Massey, started from the lost places
        gap = 0
        for i, c in enumerate(locator):
            if i <= step:
                gap ^= _mul(c, found[step - i])
        before = [0, *before]
        if not gap:
            continue
        wide = max(len(locator), len(before))
        old = locator + [0] * (wide - len(locator))
        new = [
            a ^ _mul(gap, b) for a, b in zip(old, before + [0] * (wide - len(before)), strict=True)
        ]
        if 2 * length <= step + len(lost):
            length = step + 1 + len(lost) - length
            inverse = _EXP[255 - _LOG[gap]]
            before = [_mul(inverse, c) for c in locator]
        locator = new
    while len(locator) > 1 and not locator[-1]:
        locator.pop()
    errors = len(locator) - 1
    if 2 * errors - len(lost) > checks:
        return None
    places = [p for p in range(size) if not _at(locator, 255 - (size - 1 - p))]
    if len(places) != errors:
        return None
    value = [0] * checks
    for i, a in enumerate(found):
        for j, b in enumerate(locator):
            if i + j < checks:
                value[i + j] ^= _mul(a, b)
    slope = [c if i % 2 == 0 else 0 for i, c in enumerate(locator[1:])]
    for place in places:
        power = size - 1 - place
        below = _at(slope, 255 - power)
        if not below:
            return None
        above = _mul(_at(value, 255 - power), _EXP[(power * (1 - _FIRST_ROOT)) % 255])
        word[place] ^= _mul(above, _EXP[255 - _LOG[below]])
    return None if any(syndromes()) else bytes(word)


# VDL Mode 2 ---------------------------------------------------------------------------------------

VDL_BAUD = 10_500
VDL_SPS = 4
VDL_FINE = 4  # further steps inside a sample when a burst is read
# phase changes inside the 16 symbols of the unique word, in eighths of a turn
VDL_UNIQUE = (3, 2, 4, 0, 1, 6, 4, 1, 7, 2, 5, 6, 5, 7, 3)
VDL_BITS = np.array([0, 1, 3, 2, 6, 7, 5, 4], np.uint8)  # eighths of a turn to three bits
# rows of the header code: which of 3 reserved bits, 17 length bits and 5 check bits must be even
VDL_HEADER = (0x01FFF0, 0x07E1FE8, 0x18E61E4, 0x1B6A662, 0x0D3CAA1)
VDL_LONGEST = 0x3FFF  # bits; longer ones are allowed but not seen in practice


def _vdl_scrambler(size: int) -> Bits:
    out = np.empty(size, np.uint8)
    state = 0x6959
    for i in range(size):
        bit = (state ^ (state >> 14)) & 1
        state = (state >> 1) | (bit << 14)
        out[i] = bit
    return out


_VDL_NOISE = _vdl_scrambler(20_000)


def _vdl_layout(bits: int) -> tuple[int, list[int], list[int]]:
    """Octets of data, then the data and the check octets of each block."""
    octets = (bits + 7) // 8
    sizes = [min(249, octets - i) for i in range(0, octets, 249)]
    return octets, sizes, [6 if s >= 68 else 4 if s >= 31 else 2 if s >= 3 else 0 for s in sizes]


def _vdl_header(bits: Bits) -> int | None:
    """The length of a burst in bits, from its first 25 bits, if the header code agrees."""
    word = int("".join(map(str, (bits[:25] ^ _VDL_NOISE[:25]).tolist())), 2)
    word &= (1 << 22) - 1  # the reserved bits are zero
    if any((word & row).bit_count() % 2 for row in VDL_HEADER):
        return None
    length = int(f"{word >> 5:017b}"[::-1], 2)
    return length if 100 <= length <= VDL_LONGEST else None


def _vdl_frames(bits: Bits, length: int) -> int:
    """The number of frames with a good checksum in a burst whose code words are all good."""
    octets, sizes, checks = _vdl_layout(length)
    total = octets + sum(checks)
    if bits.size < 25 + 8 * total:
        return 0
    clear = bits[: 25 + 8 * total] ^ _VDL_NOISE[: 25 + 8 * total]
    mixed = np.packbits(clear[25:], bitorder="little").tolist()
    rows = [[0] * 255 for _ in sizes]
    source = iter(mixed)
    for column in range(249):
        for row, size in zip(rows, sizes, strict=True):
            if column < size:
                row[column] = next(source)
    for column in range(6):
        for row, count in zip(rows, checks, strict=True):
            if column < count:
                row[249 + column] = next(source)
    data = b""
    for row, size, count in zip(rows, sizes, checks, strict=True):
        good: bytes | None = bytes(row)
        if count:
            good = rs_correct(bytes(row), 6, tuple(range(249 + count, 255)))
        if good is None or any(good[size:249]):
            return 0
        data += good[:size]
    stream = "".join(map(str, np.unpackbits(np.frombuffer(data, np.uint8), bitorder="little")))
    frames = 0
    for part in stream[:length].split("01111110"):
        plain = part.replace("111110", "11111")
        if len(plain) >= 88 and len(plain) % 8 == 0:
            octet = np.packbits(np.array(list(plain), np.uint8), bitorder="little").tolist()
            frames += _reflected_crc(octet, 0xFFFF) == 0xF0B8
    return frames


def _vdl_bits(iq: Complex, step: complex, count: int, sps: int) -> Bits:
    """Bits of the symbols after the first, which is only the phase to start from."""
    values = iq[::sps][: count + 1]
    values = values / np.maximum(np.abs(values), 1e-12)
    values = values * np.conj(step) ** np.arange(values.size)
    # a phase averaged over the symbols so far is a better yardstick than the last symbol alone
    yardstick = complex(values[0])
    eighths = np.exp(2j * np.pi * np.arange(8) / 8)
    out = np.empty(values.size - 1, np.int64)
    creep = 1.0 + 0j
    before = 0
    for i, value in enumerate(values[1:].tolist()):
        yardstick *= creep
        turned = value * yardstick.conjugate()
        index = round(np.angle(turned) * 4 / np.pi) % 8
        out[i] = (index - before) % 8
        before = index
        straight = value * eighths[index].conjugate()
        error = straight * yardstick.conjugate()
        creep *= 1 + 0.02j * error.imag / max(abs(yardstick), 1e-9)
        creep /= abs(creep)
        yardstick = 0.8 * yardstick + 0.2 * straight
    return np.unpackbits(VDL_BITS[out][:, None], axis=1)[:, 5:].ravel()


class Vdl2:
    """Bursts that start with the 16-symbol unique word of VDL Mode 2."""

    name = "vdl2"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("vdl2",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "bursts": Fact(low=0, high=100_000),
        "frames": Fact(low=0, high=100_000),
    }

    TRY = 0.7
    READ = 0.8
    # 16 symbols of noise line up this well about once in five hours, so two such bursts are proof
    SURE = 0.88

    def wants(self, candidate: Candidate) -> bool:
        return 7000 <= candidate.width_hz <= 28_000 and candidate.longest_s < 5.0

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        rate = VDL_BAUD * VDL_SPS
        iq = signal.resample_poly(subject.iq, *_ratio(rate, subject.rate_hz))
        if iq.size < 40 * VDL_SPS:
            return
        change = iq[VDL_SPS:] * np.conj(iq[:-VDL_SPS])
        size = np.abs(change)
        count = change.size - 14 * VDL_SPS
        total = np.zeros(count, np.complex64)
        weight = np.zeros(count, np.float32)
        for i, eighth in enumerate(VDL_UNIQUE):
            part = slice(i * VDL_SPS, i * VDL_SPS + count)
            total += change[part] * np.complex64(np.exp(-2j * np.pi * eighth / 8))
            weight += size[part]
        score = np.abs(total) / np.maximum(weight, 0.1 * float(weight.mean()) + 1e-20)
        bursts, frames, done = 0, 0, 0
        places = _peaks(score, self.TRY, 30 * VDL_SPS, 60)
        # noise has many weak places; when none of the best holds up, the rest will not either
        best = sorted(places, key=lambda p: -score[p])[:8]
        if not any(self._read(iq, p)[0] > self.READ for p in best):
            return
        for place in places:
            if place < done:
                continue
            alike, symbols, good = self._read(iq, place)
            if good or alike > self.SURE:
                bursts += 1
                frames += good
                done = place + symbols * VDL_SPS
        facts = {"bursts": bursts, "frames": frames, "carries": "data"}
        if frames:
            # a frame has passed the header code, the code words and a 16-bit checksum
            yield Evidence("vdl2", Certainty.DECODED, score_count(frames, 1), facts)
        elif bursts >= 2:
            yield Evidence("vdl2", Certainty.MEASURED, score_count(bursts, 2), facts)

    def _read(self, iq: Complex, place: int) -> tuple[float, int, int]:
        """How well the unique word fits, the symbols in the burst, and the good frames."""
        margin = 8 * VDL_SPS
        start = max(0, place - margin)
        fine = VDL_SPS * VDL_FINE

        def cut(symbols: int) -> Complex:
            piece = iq[start : place + (symbols + 16) * VDL_SPS + margin]
            return signal.resample_poly(piece, VDL_FINE, 1)

        part = cut(12)
        middle = (place - start) * VDL_FINE
        if middle < VDL_FINE or part.size < middle + 16 * fine:
            return 0.0, 0, 0
        marks = np.arange(16) * fine
        want = np.exp(-2j * np.pi * np.array(VDL_UNIQUE) / 8)
        tries = []
        for shift in range(-VDL_FINE, VDL_FINE + 1):
            at = part[middle + shift + marks]
            sums = np.sum(at[1:] * np.conj(at[:-1]) * want)
            tries.append((abs(sums), shift, sums))
        _, shift, sums = max(tries)
        # a straight line through the 16 phases gives the frequency better than the 15 changes do
        at = part[middle + shift + marks] * np.exp(
            -2j * np.pi * np.concatenate([[0], np.cumsum(VDL_UNIQUE)]) / 8
        )
        rough = sums / max(abs(sums), 1e-20)
        phases = np.unwrap(np.angle(at * np.conj(rough) ** np.arange(16)))
        step = complex(rough * np.exp(1j * np.polyfit(np.arange(16), phases, 1)[0]))
        alike = abs(np.sum(at * np.conj(step) ** np.arange(16)))
        alike /= max(4 * float(np.sqrt(np.sum(np.abs(at) ** 2))), 1e-20)
        last = middle + shift + 15 * fine
        if alike < self.READ or part.size < last + 9 * fine + 1:
            return alike, 16, 0
        length = _vdl_header(_vdl_bits(part[last:], step, 9, fine))
        if length is None:
            return alike, 16, 0
        octets, _, checks = _vdl_layout(length)
        symbols = (25 + 8 * (octets + sum(checks)) + 2) // 3
        whole = cut(symbols)[last:]
        return alike, 16 + symbols, _vdl_frames(_vdl_bits(whole, step, symbols, fine), length)


# VOR and ILS --------------------------------------------------------------------------------------


def _tone(values: NDArray[np.floating], hz: float, rate: float, tolerance: float) -> float:
    """Amplitude of the strongest tone within tolerance of hz."""
    window = np.hanning(values.size)
    n = np.arange(values.size)
    reach = max(1, round(tolerance * values.size / rate * 2))
    best = 0.0
    for offset in np.linspace(-tolerance, tolerance, 2 * reach + 1):
        turn = np.exp(-2j * np.pi * (hz + offset) / rate * n)
        best = max(best, abs(np.sum(values * window * turn)))
    return float(2 * best / window.sum())


def _around(
    values: NDArray[np.floating], rate: float, low: float, high: float, step: float
) -> float:
    """Typical amplitude of the spectrum between low and high, away from multiples of step."""
    window = np.hanning(values.size)
    size = np.abs(np.fft.rfft(values * window)) * 2 / window.sum()
    hz = np.fft.rfftfreq(values.size, 1 / rate)
    clear = 3 * rate / values.size
    away = np.abs(hz - step * np.round(hz / step))
    chosen = size[(hz > low) & (hz < high) & (away > min(clear, 0.3 * step))]
    return float(np.sqrt(np.mean(chosen**2))) if chosen.size else 0.0


_LETTERS = {key for key, letter in MORSE.items() if letter.isalpha()}


def _groups(level: NDArray[np.floating]) -> Iterator[tuple[float, tuple[str, ...]]]:
    # 100 samples/s. Bridge brief dropouts, preserving the gaps between dots.
    mask = level > 0.45 * np.percentile(level, 98)
    mask = ndimage.binary_closing(ndimage.binary_opening(mask, iterations=3), iterations=3)
    runs = np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)
    for group in np.split(runs, np.flatnonzero(runs[1:, 0] - runs[:-1, 1] > 95) + 1):
        if len(group) < 2 or group[0, 0] < 6 or group[-1, 1] > len(mask) - 6:
            continue
        starts, ends = group.T
        marks, gaps = ends - starts, starts[1:] - ends[:-1]
        if max(marks) > 51 or max(gaps) > 67:
            continue
        letters = np.split(marks, np.flatnonzero(gaps > 23) + 1)
        if len(letters) not in (2, 3, 4):
            continue
        code = tuple("".join("-" if m > 22 else "." for m in c) for c in letters)
        if all(c in _LETTERS for c in code):
            yield starts[0] / 100, code


def ident_length(envelope: NDArray[np.floating], rate: int) -> int | None:
    """Compare complete keyed groups in memory. Return only the number of letters.

    AM detection combines the sidebands. Downconvert the identification tone, then
    estimate its residual frequency before measuring dots and dashes at 100 Hz.
    """
    if len(envelope) < 12 * rate:
        return None
    audio = envelope[: 60 * rate]
    if rate % 100 == 0:
        # Project each 10 ms row onto one oscillator. The phase at the
        # next row advances by a fifth of a cycle at 1,020 Hz.
        size = rate // 100
        rows = audio[: audio.size // size * size].reshape(-1, size)
        weights = np.hanning(size)
        osc = np.exp((-2j * np.pi * 1020 / rate) * np.arange(size))
        kernel = (osc * weights / weights.sum()).astype(np.complex64)
        ident = (rows @ kernel.real + 1j * (rows @ kernel.imag)) * np.exp(
            -2j * np.pi * 0.2 * np.arange(len(rows))
        )
    else:
        shifted = (audio - audio.mean()) * np.exp(
            (-2j * np.pi * 1020 / rate) * np.arange(audio.size)
        )
        ident = signal.resample_poly(shifted, *_ratio(100, rate))
    ident = ndimage.uniform_filter1d(ident, 7)
    return _repeat(ident, float(audio.mean()))


def _repeat(ident: NDArray, reference: float) -> int | None:
    n = 4 * len(ident)
    spectrum = np.fft.fft(ident, n)
    peak = int(abs(spectrum).argmax())
    if min(peak, n - peak) * 100 / n > 10 or abs(spectrum[peak]) < 0.001 * n * reference:
        return None
    phase = 2 * np.pi * peak * np.arange(len(ident)) / n + np.angle(spectrum[peak])
    level = (ident * np.exp(-1j * phase)).real
    ac = signal.correlate(level - level.mean(), level - level.mean())[len(level) - 1 :]
    lag = 400 + int(np.argmax(ac[400:2500]))
    if ac[0] <= 0 or ac[lag] < 0.20 * ac[0]:
        return None
    groups = list(_groups(level))
    if len(groups) < 2:
        return None
    code, count = Counter(code for _, code in groups).most_common(1)[0]
    if 2 * count <= len(groups):
        return None
    times = [t for t, other in groups if code == other]
    if any(abs(dt * 100 - round(dt * 100 / lag) * lag) > 18 for dt in np.diff(times)):
        return None
    return len(code)


VOR_REACH_HZ = 11_500  # the 9,960 Hz subcarrier and its swing


class Vor:
    """A carrier with 30 Hz AM and a 9,960 Hz subcarrier that swings by 480 Hz, 30 times a second.

    A slice detector, because the carrier and the two subcarrier sidebands are usually three
    candidates.
    """

    name = "vor"
    version = 2
    scope: Literal["slice"] = "slice"
    types = ("vor",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "ident_letters": Fact(unit="letters", low=2, high=4),
        "depth_30": Fact(unit="%", low=0, high=100),
        "depth_9960": Fact(unit="%", low=0, high=100),
        "swing": Fact(unit="Hz", low=0, high=1000),
    }

    RATE = 48_000
    SLOW = 2400

    def wants(self, candidate: Candidate) -> bool:
        return (
            107_990_000 <= candidate.centre_hz <= 117_985_000
            and candidate.width_hz <= 35_000
            and candidate.snr_db > 3
            and candidate.duty > 0.1  # a weak one seems to come and go
        )

    def examine(self, subject: SliceSubject, context: Context) -> Iterable[Evidence]:
        for candidate in subject.candidates:
            carrier = self._carrier(subject.survey, candidate)
            if carrier is None:
                continue
            seconds = min(2.0, subject.survey.seconds)
            iq = subject.tune(carrier, 60_000, 0.0, seconds, self.RATE)
            found = self._measure(iq)
            if found is not None:
                if subject.survey.seconds >= 12:
                    # Each tune reads wideband samples, so bound its working set.
                    envelopes = [
                        np.abs(subject.tune(carrier, 60000, t, 1, self.RATE))
                        for t in range(min(60, int(subject.survey.seconds)))
                    ]
                    letters = ident_length(np.concatenate(envelopes), self.RATE)
                    if letters is not None:
                        found[1]["ident_letters"] = letters
                reach = (round(carrier) - VOR_REACH_HZ, round(carrier) + VOR_REACH_HZ)
                yield Evidence(
                    "vor", Certainty.MEASURED, found[0], found[1], candidate, covers=reach
                )

    def channel_ident_length(self, iq: Complex, rate: int) -> int | None:
        """Check a pre-cut VOR channel without resampling the full identification."""
        if rate < 24000 or len(iq) < 12 * rate:
            return None
        head = iq[: 2 * rate]
        if rate != self.RATE:
            head = signal.resample_poly(head, *_ratio(self.RATE, rate))
        if self._measure(head) is None:
            return None
        return ident_length(np.abs(iq[: 60 * rate]), rate)

    def _carrier(self, survey: Survey, candidate: Candidate) -> float | None:
        """The carrier of a candidate, if the survey shows something 9,960 Hz to one side of it."""
        over = 10 ** ((survey.mean_db - survey.floor_db) / 10)
        low, high = survey.index(candidate.low_hz), survey.index(candidate.high_hz)
        top = low + int(np.argmax(over[low : high + 1]))
        near = slice(max(0, top - 1), top + 2)
        carrier = float(np.average(survey.freqs[near], weights=over[near]))
        for side in (-9960, 9960):
            middle = survey.index(carrier + side)
            beside = float(over[max(0, middle - 1) : middle + 2].max())
            if 1.25 < beside < 0.3 * over[top]:
                return carrier
        return None

    def _measure(self, iq: Complex) -> tuple[float, dict[str, float | str]] | None:
        envelope = np.abs(iq[200:-200])
        audio = envelope / max(float(envelope.mean()), 1e-12) - 1
        slow = signal.resample_poly(audio, 1, self.RATE // self.SLOW)
        depth = _tone(slow, 30, self.SLOW, 0.3)
        noise = _around(slow, self.SLOW, 8, 400, 30)
        if not 0.08 < depth < 0.6 or depth < 5 * noise:
            return None
        n = np.arange(audio.size)
        side = signal.resample_poly(
            audio * np.exp(-2j * np.pi * (9960 / self.RATE * n % 1.0)), 1, self.RATE // self.SLOW
        )
        swing = np.angle(side[1:] * np.conj(side[:-1])) * self.SLOW / (2 * np.pi)
        moved = _tone(swing, 30, self.SLOW, 0.3)
        rest = _around(swing, self.SLOW, 8, 400, 30)
        sub = 2 * float(np.sqrt(np.mean(np.abs(side) ** 2)))
        # 15 to 17 times 30 Hz, and some room for noise
        if not 380 < moved < 580 or moved < 5 * rest or not 0.08 < sub < 0.8:
            return None
        score = score_db(20 * np.log10(min(depth / noise, moved / max(rest, 1e-9)) / 5))
        facts: dict[str, float | str] = {
            "depth_30": round(100 * depth, 1),
            "depth_9960": round(100 * sub, 1),
            "swing": round(moved),
            "carries": "position",
        }
        return score, facts


def _localiser(iq: Complex, rate: int) -> int | None:
    """Combine the two identification sidebands relative to the stronger carrier.

    A dual-frequency localiser can have poor AM contrast in the full envelope.
    Require both localiser tones on this carrier and reject the VOR reference.
    """
    if rate < 20000 or rate % 100 or len(iq) < 12 * rate:
        return None
    x = iq[: min(len(iq) // rate, 60) * rate]
    psd = (abs(fft.fft(x.reshape(-1, rate))) ** 2).mean(0)
    centre = (int(psd.argmax()) + rate // 2) % rate - rate // 2
    carrier = float(psd[centre])
    if abs(centre) > 7000 or carrier <= 1000 * np.median(psd):
        return None

    def depth(hz: int) -> float:
        return min(psd[centre - hz], psd[centre + hz]) / carrier

    weak, strong = sorted((depth(90), depth(150)))
    if depth(30) > 0.001 or strong <= 0.001 or weak <= 0.00002:
        return None
    rows = x.reshape(-1, rate // 100)
    t = np.arange(rate // 100) / rate
    elapsed = np.arange(len(rows)) / 100

    def mix(hz: int) -> NDArray:
        osc = np.exp(-2j * np.pi * hz * t).astype(np.complex64)
        return (rows @ osc) * np.exp(-2j * np.pi * hz * elapsed)

    ref = ndimage.uniform_filter1d(mix(centre), 9)
    ident = mix(centre + 1020) * ref.conj() + mix(centre - 1020).conj() * ref
    return _repeat(ndimage.uniform_filter1d(ident, 9), float(np.mean(abs(ref) ** 2)))


class Ils:
    """A carrier with tones of 90 and 150 Hz and none of 30 Hz."""

    name = "ils"
    version = 2
    scope: Literal["channel"] = "channel"
    types = ("ils",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "role": Fact(words=frozenset({"localiser", "glide-path"})),
        "ident_letters": Fact(unit="letters", low=2, high=4),
        "depth_90": Fact(unit="%", low=0, high=100),
        "depth_150": Fact(unit="%", low=0, high=100),
    }

    RATE = 1000
    BANDS = ((108_000_000, 112_000_000, "localiser"), (328_600_000, 335_400_000, "glide-path"))

    def _role(self, hz: float) -> str | None:
        return next((role for low, high, role in self.BANDS if low <= hz <= high), None)

    def wants(self, candidate: Candidate) -> bool:
        return (
            self._role(candidate.centre_hz) is not None
            and candidate.width_hz <= 12_000
            and candidate.duty > 0.1  # a weak one seems to come and go
        )

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        role = self._role(subject.candidate.centre_hz)
        longest = max(subject.pieces, key=lambda p: p.stop - p.start, default=slice(0, 0))
        if role is None:
            return
        evidence = next(self._tones(subject, role, longest), None)
        if evidence is not None:
            yield evidence
        elif role == "localiser":
            length = _localiser(subject.iq[longest], subject.rate_hz)
            if length is not None:
                yield Evidence(
                    "ils",
                    Certainty.MEASURED,
                    0.8,
                    {"role": role, "ident_letters": length, "carries": "position"},
                )

    def _tones(self, subject: Channel, role: str, longest: slice) -> Iterator[Evidence]:
        envelope = subject.envelope[longest][: 4 * subject.rate_hz]
        if envelope.size < 0.8 * subject.rate_hz:
            return
        audio = envelope / max(float(envelope.mean()), 1e-12) - 1
        audio = signal.resample_poly(audio, *_ratio(self.RATE, subject.rate_hz))[20:-20]
        low, high = _tone(audio, 90, self.RATE, 2.25), _tone(audio, 150, self.RATE, 3.75)
        noise = max(_around(audio, self.RATE, 15, 400, 30), 1e-9)
        weak, strong = min(low, high), max(low, high)
        # far to one side of the beam one tone is several times the other
        if weak < 0.02 or weak < 4 * noise or not 0.15 < low + high < 1.0:
            return
        # a VOR has 30 Hz, and a buzz has every multiple of its lowest tone
        if any(_tone(audio, hz, self.RATE, 1.0) > 0.3 * strong for hz in (30, 60, 120)):
            return
        facts = {
            "role": role,
            "depth_90": round(100 * low, 1),
            "depth_150": round(100 * high, 1),
            "carries": "position",
        }
        if role == "localiser":
            letters = ident_length(subject.envelope[longest], subject.rate_hz)
            if letters is not None:
                facts["ident_letters"] = letters
        yield Evidence("ils", Certainty.MEASURED, score_db(20 * np.log10(weak / noise / 4)), facts)


# DME ----------------------------------------------------------------------------------------------

DME_SIGMA = 3.5e-6 / (2 * np.sqrt(2 * np.log(2)))  # pulses are 3.5 us long at half amplitude


@dataclass(frozen=True, slots=True)
class _Pulses:
    times: NDArray[np.float64]  # seconds
    power: NDArray[np.float32]
    noise: float
    length: float  # typical length at half amplitude


class Dme:
    """Pairs of 3.5 us pulses, 12, 30 or 36 us apart, on a whole number of MHz.

    A slice detector: pulses this short fill only a few hundredths of a row of the burst map, so
    weak stations never become candidates.
    """

    name = "dme"
    version = 1
    scope: Literal["slice"] = "slice"
    types = ("dme",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "spacing": Fact(unit="us", low=5, high=50),
        "pairs": Fact(unit="1/s", low=0, high=10_000),
        "mode": Fact(words=frozenset({"X", "Y"})),
    }

    RATE = 2_000_000
    CHUNK = 0.25
    CHUNKS = 4
    SPACINGS = ((12.0, "X"), (30.0, "Y"), (36.0, "Y"))

    def wants(self, candidate: Candidate) -> bool:
        return False  # it looks for its own

    def examine(self, subject: SliceSubject, context: Context) -> Iterable[Evidence]:
        survey = subject.survey
        low, high = _usable_hz(survey)
        first = max(960, int(np.ceil((low + 2e5) / 1e6)))
        last = min(1215, int((high - 2e5) // 1e6))
        if first > last:
            return
        chunks = min(self.CHUNKS, int(survey.seconds / self.CHUNK))
        starts = np.linspace(0, survey.seconds - self.CHUNK, max(1, chunks))
        heard: dict[int, list[_Pulses]] = {mhz: [] for mhz in range(first, last + 1)}
        for start in starts.tolist():
            iq = subject.read(start, self.CHUNK)
            spectrum = fft.fft(iq, workers=1)
            for mhz, found in heard.items():
                found.append(self._pulses(spectrum, mhz * 1e6 - survey.centre_hz, survey.rate_hz))
        for mhz, found in heard.items():
            yield from self._judge(survey, mhz * 1e6, found)

    def _pulses(self, spectrum: Complex, offset_hz: float, rate_hz: int) -> _Pulses:
        size = spectrum.size
        step = rate_hz / size
        count = round(self.RATE / step)
        index = np.fft.fftfreq(count, 1 / count)
        taps = np.exp(-0.5 * (2 * np.pi * index * step * DME_SIGMA) ** 2)
        middle = round(offset_hz / step)
        part = spectrum[(index.astype(np.int64) + middle) % size] * taps
        power = np.abs(fft.ifft(part, workers=1) * (count / size)) ** 2
        noise = float(np.median(power)) / np.log(2)
        places, _ = signal.find_peaks(power, height=10 * noise, distance=6)
        if places.size > 2 and places.size < 0.05 * count:
            widths = signal.peak_widths(power, places, rel_height=0.75)[0]
            length = float(np.median(widths)) / self.RATE
        else:
            length = 0.0
        edge = np.clip(places, 1, count - 2)
        left, mid, right = np.sqrt(power[edge - 1]), np.sqrt(power[edge]), np.sqrt(power[edge + 1])
        shift = 0.5 * (left - right) / np.minimum(left - 2 * mid + right, -1e-20)
        return _Pulses((edge + shift) / self.RATE, power[places], noise, length)

    def _judge(self, survey: Survey, hz: float, found: list[_Pulses]) -> Iterator[Evidence]:
        total = sum(p.times.size for p in found)
        if total < 20:
            return
        length = float(np.median([p.length for p in found if p.length]) if total else 0)
        # the filter makes a true pulse 1.4 times as long; this drops data chips and radar
        if not 3.9e-6 < length < 6.2e-6:
            return
        gaps = []
        for p in found:
            for ahead in (1, 2, 3):
                wait = 1e6 * (p.times[ahead:] - p.times[:-ahead])
                alike = np.abs(np.log(p.power[ahead:] / p.power[:-ahead])) < np.log(3)
                gaps.append(wait[alike & (wait < 60)])
        gap = np.concatenate(gaps)
        near = np.stack([np.abs(gap - s) < 0.8 for s, _ in self.SPACINGS])
        other = np.count_nonzero(~near.any(axis=0) & (gap > 7)) * 1.6 / (53 - 4.8)
        counts = near.sum(axis=1)
        best = int(np.argmax(counts))
        count = int(counts[best])
        needed = max(15.0, 5 * other + 10, 0.15 * total)
        if count < needed:
            return
        seconds = self.CHUNK * len(found)
        power = np.concatenate([p.power for p in found])
        noise = float(np.mean([p.noise for p in found]))
        # from the peak behind the matched filter to the mean over a pulse in its own width
        snr = float(np.median(power)) / noise * 0.25
        candidate = _found(survey, hz, 400_000, snr, total / seconds * 7e-6)
        mode = self.SPACINGS[best][1]
        facts = {
            "spacing": round(float(np.median(gap[near[best]])), 1),
            "pairs": round(count / seconds),
            "mode": mode,
            "carries": "position",
        }
        margin = 10 * np.log10(count / needed)
        yield Evidence("dme", Certainty.MEASURED, score_db(margin), facts, candidate)


# UAT ----------------------------------------------------------------------------------------------

UAT_HZ = 978_000_000
UAT_BAUD = 25e6 / 24
UAT_SPS = 8
UAT_AIR = 0xEACDDA4E2  # the ground's sync word is the same with every bit turned over
UAT_WRONG = 4  # bits of the 36


class Uat:
    """Messages at 1.041667 Mbit/s on 978 MHz, proved by their Reed-Solomon code words."""

    name = "uat"
    version = 1
    scope: Literal["slice"] = "slice"
    types = ("uat",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "messages": Fact(low=0, high=1_000_000),
        "from_ground": Fact(low=0, high=1_000_000),
    }

    CHUNK = 0.5
    CHUNKS = 4

    def wants(self, candidate: Candidate) -> bool:
        return False  # its channel is wider than any that the core cuts out

    def examine(self, subject: SliceSubject, context: Context) -> Iterable[Evidence]:
        survey = subject.survey
        low, high = _usable_hz(survey)
        if not low + 6e5 <= UAT_HZ <= high - 6e5:
            return
        chunks = min(self.CHUNKS, int(survey.seconds / self.CHUNK))
        air = ground = 0
        noise = survey.noise_density(UAT_HZ - 650e3, UAT_HZ + 650e3) * 1.3e6
        level: list[float] = []
        on = 0.0
        for start in np.linspace(0, survey.seconds - self.CHUNK, max(1, chunks)).tolist():
            iq = self._on_air(subject, start, noise)
            if iq.size < 1000:
                continue
            on += iq.size / survey.rate_hz
            level.append(float(np.mean(np.abs(iq) ** 2)))
            more = self._messages(iq, survey.rate_hz)
            air, ground = air + more[0], ground + more[1]
        if not air + ground:
            return
        # a random word passes about once in 10^9, and noise offers a handful of sync words a second
        snr = float(np.mean(level)) / noise - 1
        duty = on / (self.CHUNK * max(1, chunks))
        yield Evidence(
            "uat",
            Certainty.DECODED,
            score_count(air + ground, 1),
            {
                "messages": air + ground,
                "from_ground": ground,
                "carries": "position" if air else "data",
            },
            _found(survey, UAT_HZ, 1_300_000, snr, duty),
            covers=(UAT_HZ - 650_000, UAT_HZ + 650_000),
        )

    def _on_air(self, subject: SliceSubject, start: float, noise: float) -> Complex:
        """The samples around 978 MHz, joined, of the times when there is more than noise."""
        rate = subject.survey.rate_hz
        iq = subject.read(start, self.CHUNK)
        offset = (UAT_HZ - subject.survey.centre_hz) / rate
        if offset:
            iq = iq * np.exp(-2j * np.pi * (offset * np.arange(iq.size) % 1.0)).astype(np.complex64)
        taps = signal.firwin(round(rate / 40e3) | 1, 700e3, fs=rate).astype(np.float32)
        iq = signal.oaconvolve(iq, taps, mode="same")
        power = ndimage.uniform_filter1d(np.abs(iq) ** 2, round(100e-6 * rate))
        busy = ndimage.maximum_filter1d(power > 2 * noise, round(200e-6 * rate) | 1)
        return iq[busy].astype(np.complex64)

    def _messages(self, iq: Complex, rate_hz: int) -> tuple[int, int]:
        iq = signal.resample_poly(iq, *_ratio(UAT_BAUD * UAT_SPS, rate_hz))
        # the change of phase over a whole bit: up for one, down for zero
        turn = np.angle(iq[UAT_SPS:] * np.conj(iq[:-UAT_SPS]))
        sync = np.array([1 if UAT_AIR >> (35 - i) & 1 else -1 for i in range(36)], np.float32)
        hits: list[tuple[int, int]] = []
        for phase in range(UAT_SPS):
            signs = np.sign(turn[phase::UAT_SPS])
            if signs.size < 300:
                return 0, 0
            match = np.correlate(signs, sync, mode="valid")
            for index in np.flatnonzero(np.abs(match) >= 36 - 2 * UAT_WRONG).tolist():
                hits.append((phase + index * UAT_SPS, 1 if match[index] > 0 else -1))
        air = ground = 0
        done = -1
        for start, kind in sorted(hits):
            if start < done:
                continue
            bits = self._bits(turn, start, kind, sync)
            octets = self._air(bits) if kind > 0 else self._ground(bits)
            if octets:
                done = start + (36 + 8 * octets) * UAT_SPS - UAT_SPS
                air, ground = air + (kind > 0), ground + (kind < 0)
        return air, ground

    def _bits(self, turn: NDArray[np.floating], start: int, kind: int, sync: NDArray) -> bytes:
        size = 36 + 8 * (48 if kind > 0 else 552)
        values = turn[start : start + size * UAT_SPS : UAT_SPS]
        known = values[:36]
        # halfway between the ones and the zeros of the sync word is where the carrier really is
        middle = (known[kind * sync > 0].mean() + known[kind * sync < 0].mean()) / 2
        return np.packbits(values[36:] > middle).tobytes()

    def _air(self, data: bytes) -> int:
        """Octets of an aircraft message, or 0. The first five bits are zero in a short one only."""
        if len(data) >= 48:
            long = rs_correct(data[:48], 14)
            if long is not None and long[0] >> 3:
                return 48
        if len(data) >= 30:
            short = rs_correct(data[:30], 12)
            if short is not None and not short[0] >> 3:
                return 30
        return 0

    def _ground(self, data: bytes) -> int:
        if len(data) < 552:
            return 0
        return 552 if all(rs_correct(data[i:552:6], 20) for i in range(6)) else 0


DETECTORS = (Acars(), Vdl2(), Vor(), Ils(), Dme(), Uat())
