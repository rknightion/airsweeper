"""Detectors for weather balloon transmitters (radiosondes).

No maker publishes its format. Sync words, rates and frame lengths come from open research:
rs1729/RS and dbdexter-dev/sondedump, read for facts only. None of this has been tried on a real recording.
Least certain: the frame interval of the M20 (taken to be a second, as for the M10), and everything
about the LMS6 beyond its sync word and block length. The LMS6 variant at 1680 MHz, with its other
rate, is not covered.

A name is measured when two or more sync words come at the interval of the frames. It is decoded
when a check of the frame passes. How often would noise do that? Eight seconds hold at most 77,000
chips, read at 4 timings and both ways up: 6e5 places. A sync word of 32 chips may have 3 wrong,
which random chips manage 1.3e-6 of the time, so at most one false sync word a recording.

- RS41: the word has 64 chips, and then a block with a known number and length must pass a 16-bit
  check: below 1e-10.
- M10 and M20: the length and type bytes must be one of 7 pairs (1e-4), and the frame must pass a
  16-bit check: 1e-9.
- DFM: 28 of 33 words of the Hamming code must be right, 1 in 16 each by chance: below 1e-25.
- Meisei: 3 of 6 words must pass 12 check bits: 3e-10, after a sync word of 48 chips.
- iMet-4: a packet must start with one of 4 pairs of bytes, have a start and a stop bit around each
  of 14 bytes or more, and pass a 16-bit check: 4e5 places / 2^14 / 2^28 / 2^16 = 1e-12.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.detectors.hdlc import Bits, Floats, heard, slices, smooth, tones
from airsweeper.model import CARRIES, Candidate, Certainty, Evidence, Fact, score_count

SECONDS = 8.0  # of the channel that are looked at
FINE = 4  # samples in a chip
MOST = 60  # sync words of one kind that are followed up

FACTS: Mapping[str, Fact] = {
    "frames": Fact(unit="frames", low=1, high=100_000),
    "carries": CARRIES,
    "encrypted": Fact(flag=True),
}


@dataclass(frozen=True, slots=True)
class Sync:
    """A sync word as it is on air, after any line code."""

    kind: str
    chips: str
    baud: float
    every_s: float
    likeness: float  # correlation needed


SYNCS = (
    Sync(
        "rs41", "0000100001101101010100111000100001000100011010010100100000011111", 4800, 1.0, 0.7
    ),
    Sync(
        "lms6",
        "0101011000001000000111001001011100011010101001110011110100111110",
        4800,
        4160 / 4800,
        0.7,
    ),
    Sync("imet", "0000000001010101010100010010010001001001", 4800, 1.0, 0.8),
    Sync("dfm", "10011010100110010101101001010101", 2500, 560 / 2500, 0.8),
    Sync("meteomodem", "10011001100110010100110010011001", 9600, 1.0, 0.8),
    Sync("meisei", "110011001101001101001101010100101010110010101010", 2400, 0.5, 0.75),
    Sync("meisei", "101010101011010100101011001101001100101011001101", 2400, 0.5, 0.75),
)

RS41_MASK = np.frombuffer(
    bytes.fromhex(
        "96833e51b14908983205590ef944c6262160c2ea795d6da15469470cdce85cf1"
        "f776827f0799a22c937c3063f5102e61d0bcb4b606aaf423786e3baebf7b4cc1"
    ),
    np.uint8,
)
RS41_BLOCKS = {0x79, 0x7A, 0x7B, 0x7C, 0x7D, 0x7F, 0x80, 0x76}
RS41_HIDDEN = 0x80  # block of the military version, whose content is encrypted
M10_HEADS = {(0x64, 0x9F), (0x66, 0x9F), (0x76, 0x9F), (0x64, 0xAF), (0x64, 0x49), (0x64, 0x8F)}
M20_HEAD = (0x45, 0x20)
IMET_LENGTHS = {(1, 1): 14, (1, 2): 18, (1, 4): 20, (1, 5): 30}


@dataclass(frozen=True, slots=True)
class Hit:
    at: float  # the middle of the first chip, in samples of the fine grid
    time_s: float
    level: float
    turned: bool


@dataclass(frozen=True, slots=True)
class Frame:
    kind: str
    hit: Hit
    good: bool
    hidden: bool = False


def crc16(data: bytes, start: int) -> int:
    value = start
    for byte in data:
        value ^= byte << 8
        for _ in range(8):
            value = (value << 1 ^ (0x1021 if value & 0x8000 else 0)) & 0xFFFF
    return value


def modem_check(data: bytes) -> int:
    """The check that Meteomodem made up: each step mixes the byte with bits of the last value."""
    value = 0
    for byte in data:
        turned = (byte >> 1 | byte << 7) & 0xFF
        turned ^= turned >> 2
        even = (value ^ value >> 2 ^ value >> 4) & 1
        odd = (value >> 1 ^ value >> 3 ^ value >> 5) & 1
        high = value >> 7 & 0xFF
        mixed = (value & 0x3F | even << 6 | odd << 7) ^ high ^ high >> 2
        value = (value & 0xFF) << 8 | (turned ^ mixed)
    return value


class Chips:
    """The discriminator output of a channel at four samples a chip."""

    def __init__(self, hz: Floats, rate: float, baud: float) -> None:
        self.step = rate / baud / FINE
        even = smooth(hz, rate / baud)
        self.values = np.interp(
            np.arange(int((hz.size - 1) / self.step)) * self.step, np.arange(hz.size), even
        ).astype(np.float32)
        self.size = fft.next_fast_len(self.values.size + 512, real=True)
        self.spectrum = fft.rfft(self.values, self.size)
        self.sums = np.concatenate([[0.0], np.cumsum(self.values, dtype=np.float64)])
        self.squares = np.concatenate([[0.0], np.cumsum(self.values.astype(np.float64) ** 2)])

    def find(self, sync: Sync, times: NDArray[np.float64], rate: float) -> list[Hit]:
        word = np.array([1.0 if chip == "1" else -1.0 for chip in sync.chips])
        lean = float(word.mean())
        shape = np.repeat(word - lean, FINE).astype(np.float32)
        count = self.values.size - shape.size
        if count <= 0:
            return []
        match = fft.irfft(self.spectrum * np.conj(fft.rfft(shape, self.size)), self.size)[:count]
        total = self.sums[shape.size :][:count] - self.sums[:count]
        spread = self.squares[shape.size :][:count] - self.squares[:count] - total**2 / shape.size
        power = float(np.sum(shape**2))
        like = match / np.sqrt(np.maximum(spread, 1.0) * power)
        near = np.flatnonzero(np.abs(like) > sync.likeness)
        out: list[Hit] = []
        for group in np.split(near, np.flatnonzero(np.diff(near) > shape.size // 2) + 1)[:MOST]:
            if not group.size:
                continue
            top = int(group[np.argmax(np.abs(like[group]))])
            swing = float(match[top]) / power
            level = float(total[top]) / shape.size - swing * lean
            at = top + (FINE - 1) / 2
            sample = min(round(top * self.step), times.size - 1)
            out.append(Hit(at, float(times[sample]), level, swing < 0))
        return out

    def read(self, hit: Hit, first: int, count: int, baud_ratio: float = 1.0) -> Bits | None:
        """Chips from the sync word on, or None when the recording ends before."""
        at = hit.at + (first + np.arange(count)) * FINE / baud_ratio
        if at[-1] >= self.values.size - 1:
            return None
        low = at.astype(np.int64)
        share = at - low
        values = self.values[low] * (1 - share) + self.values[low + 1] * share
        return ((values > hit.level) ^ hit.turned).astype(np.uint8)


def read_rs41(chips: Chips, hit: Hit) -> Frame:
    raw = chips.read(hit, 0, 518 * 8)
    if raw is None:
        raw = chips.read(hit, 0, 320 * 8)
    if raw is None:
        return Frame("rs41", hit, good=False)
    packed = np.packbits(raw, bitorder="little")
    data = (packed ^ np.resize(RS41_MASK, packed.size)).tobytes()
    if data[0x38] == 0x0F:
        data = data[:320]
    at, good, hidden = 0x39, False, False
    while at + 4 <= len(data) and data[at] in RS41_BLOCKS:
        end = at + 2 + data[at + 1]
        if end + 2 > len(data):
            break
        if crc16(data[at + 2 : end], 0xFFFF) == int.from_bytes(data[end : end + 2], "little"):
            good = True
            hidden |= data[at] == RS41_HIDDEN
        at = end + 2
    return Frame("rs41", hit, good, hidden)


def read_dfm(chips: Chips, hit: Hit) -> Frame:
    raw = chips.read(hit, 32, 528)
    if raw is None:
        return Frame("dfm", hit, good=False)
    bits = raw[1::2]
    right = 0
    for start, words in ((0, 7), (56, 13), (160, 13)):
        a, b, c, d, *checks = bits[start : start + 8 * words].reshape(8, words)
        wanted = (b ^ c ^ d, a ^ c ^ d, a ^ b ^ d, a ^ b ^ c)
        wrong = [check ^ value for check, value in zip(checks, wanted, strict=True)]
        right += int(np.sum(np.max(wrong, axis=0) == 0))
    return Frame("dfm", hit, right >= 28)


def read_meteomodem(chips: Chips, hit: Hit) -> Frame | None:
    """M10 or M20 by the first two bytes. The M10 is a little faster, so both rates are tried."""
    seen = None
    for ratio in (1.0, 9616 / 9600):
        head = chips.read(hit, 32, 32, ratio)
        if head is None:
            return None
        length, type_byte = np.packbits(head[::2] ^ head[1::2]).tolist()
        kind = "m20" if (length, type_byte) == M20_HEAD else "m10"
        if kind == "m10" and (length, type_byte) not in M10_HEADS:
            continue
        raw = chips.read(hit, 32, 16 * (length + 1), ratio)
        good = False
        if raw is not None:
            data = np.packbits(raw[::2] ^ raw[1::2]).tobytes()
            good = modem_check(data[:-2]) == int.from_bytes(data[-2:], "big")
        seen = Frame(kind, hit, good)
        if good:
            break
    return seen


def bch_passes(word: Bits) -> bool:
    """The code of the Meisei: 34 bits and 12 check bits, x^12+x^10+x^8+x^5+x^4+x^3+1."""
    value = int("".join(map(str, word.tolist())), 2)
    for place in range(45, 11, -1):
        if value >> place & 1:
            value ^= 0x1539 << place - 12
    return value == 0


def read_meisei(chips: Chips, hit: Hit) -> Frame:
    raw = chips.read(hit, 48, 552)
    if raw is None:
        return Frame("meisei", hit, good=False)
    words = (raw[::2] == raw[1::2]).astype(np.uint8).reshape(6, 46)
    # words of nothing but zeros pass any such check, so they do not count
    return Frame("meisei", hit, sum(bool(w.any()) and bch_passes(w) for w in words) >= 3)


def follow(sync: Sync, chips: Chips, hit: Hit) -> Frame | None:
    match sync.kind:
        case "rs41":
            return read_rs41(chips, hit)
        case "dfm":
            return read_dfm(chips, hit)
        case "meteomodem":
            return read_meteomodem(chips, hit)
        case "meisei":
            return read_meisei(chips, hit)
    return Frame(sync.kind, hit, good=False)


def in_step(frames: list[Frame], every_s: float, chip_s: float) -> int:
    """How many frames have another at a whole number of intervals from them, the same way up."""
    count = 0
    for frame in frames:
        for other in frames:
            gap = abs(other.hit.time_s - frame.hit.time_s)
            whole = round(gap / every_s)
            close = abs(gap - whole * every_s) < 2 * chip_s + 0.0005 * gap
            if whole and close and other.hit.turned == frame.hit.turned:
                count += 1
                break
    return count


def report(kind: str, count: int, good: int, hidden: bool = False) -> Evidence:
    facts: dict[str, float | str | bool] = {"frames": good or count, "carries": "position"}
    if kind == "rs41" and good:
        facts["encrypted"] = hidden
    if good:
        return Evidence(kind, Certainty.DECODED, score_count(good, 1), facts)
    return Evidence(kind, Certainty.MEASURED, score_count(count, 2), facts)


def imet_packets(streams: Iterable[Bits]) -> int:
    """Packets of the iMet-4 whose check passes, at the timing that has the most."""
    best = 0
    for bits in streams:
        size = bits.size - 9
        if size < 200:
            continue
        value = sum(bits[1 + k : 1 + k + size - 1].astype(np.int16) << k for k in range(8))
        framed = (bits[: size - 1] == 0) & (bits[9 : 9 + size - 1] == 1)
        value = np.where(framed, value, -1)
        good = 0
        for start in np.flatnonzero((value[:-10] == 1) & (value[10:] > 0)).tolist():
            length = IMET_LENGTHS.get((1, int(value[start + 10])))
            data = value[start : start + 10 * (length or 0) : 10]
            if length and data.size == length and data.min() >= 0:
                good += crc16(data.astype(np.uint8).tobytes(), 0x1D0F) == 0
        best = max(best, good)
    return best


class Sondes:
    name = "sondes"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("rs41", "dfm", "m10", "m20", "imet", "lms6", "meisei")
    needs = ()
    facts = FACTS

    def wants(self, candidate: Candidate) -> bool:
        return 3_000 <= candidate.width_hz <= 40_000 and candidate.on_air_s >= 0.2

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        rate = subject.rate_hz
        hz = np.clip(subject.phase_step_hz[: round(SECONDS * rate)], -12_000, 12_000)
        if hz.size < 0.4 * rate:
            return
        times = np.arange(hz.size) / rate
        # joined pieces keep the time at which each was sent
        for piece, span in zip(subject.pieces, subject.times, strict=True):
            times[piece] += span.start - piece.start / rate
        made: dict[float, Chips] = {}
        found: dict[str, list[Frame]] = {}
        needed: dict[str, Sync] = {}
        for sync in SYNCS:
            if sync.baud not in made:
                made[sync.baud] = Chips(hz, rate, sync.baud)
            chips = made[sync.baud]
            by_kind: dict[str, list[Frame]] = {}
            for hit in chips.find(sync, times, rate):
                frame = follow(sync, chips, hit)
                if frame:
                    by_kind.setdefault(frame.kind, []).append(frame)
            for kind, frames in by_kind.items():
                needed[kind] = sync
                stepped = in_step(frames, sync.every_s, 1 / sync.baud)
                if stepped >= 2 or any(frame.good for frame in frames):
                    found.setdefault(kind, []).extend(frames)
        for kind, frames in found.items():
            good = [frame for frame in frames if frame.good]
            yield report(kind, len(frames), len(good), any(frame.hidden for frame in good))
        if "imet" not in found:
            yield from self.imet4(subject)

    @staticmethod
    def imet4(subject: Channel) -> Iterable[Evidence]:
        """The older iMet sends audio tones, which have no sync word but do have checks."""
        on_air = heard(subject, SECONDS, 0.2)
        if on_air.hz.size < 0.2 * on_air.rate:
            return
        hz = np.clip(on_air.hz, -8000, 8000)
        audio = tones(hz, on_air.rate, 1200.0, 2200.0, 1200.0)
        if audio is not None:
            good = imet_packets(slices(audio, on_air.stretches, on_air.rate / 1200))
            if good:
                yield report("imet", good, good)


DETECTORS = (Sondes(),)
