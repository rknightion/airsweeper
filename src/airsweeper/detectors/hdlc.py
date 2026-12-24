"""Detectors for signals that use HDLC frames: AIS, AX.25 packet at 1200 and 9600 baud, and APRS.

Sources: ITU-R M.1371-6 annexes 2 and 7 (AIS), AX.25 version 2.2 (frames and addresses), ISO/IEC
13239 (frame check sequence), G3RUH's "9600 Baud Packet Radio Modem Design" (the scrambler) and the
APRS Protocol Reference 1.2 (the data type identifiers).

How often would noise pass? Count the trials for the longest channel, 20 seconds at 9600 baud:
192,000 bits, each read at 4 timings, gives 768,000 places. A flag appears by chance at 1 place in
256, so 3,000 stretches start with a flag.

AX.25: the stretch must end with a flag before any run of six ones, hold whole bytes (1 in 8) and
pass the 16-bit check (1 in 65,536): 3,000 / 8 / 65,536 = 6e-3 a recording, which is far too often.
So the addresses must be well formed as well. Each of their 12 characters is one of 37 out of 256
values, which takes this to about 6e-13.

AIS has no such field. Three things make up for it. The bits before the flag must be the training
sequence: 16 bits that alternate with at most one error happen 1 time in 1,900. The length must be
one that the standard gives for the message number: for most numbers that is a single length, and a
chance flag falls there about 1 time in 1,000. With the 16-bit check this gives 3,000 / 1,900 /
1,000 / 65,536 = 2e-11 for a message number with one length. The few numbers with a free length
(binary and text messages) allow some 100 lengths, and make it 5e-10 at worst.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage, signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import CARRIES, Candidate, Certainty, Evidence, Fact, score_count

type Floats = NDArray[np.floating]
type Bits = NDArray[np.uint8]

TIMINGS = 4
FRAMES = Fact(unit="frames", low=1, high=100_000)
GOOD_CHECK = 0xF0B8  # what the check gives over a frame and its own check sequence


def _check_table() -> list[int]:
    table = []
    for value in range(256):
        for _ in range(8):
            value = value >> 1 ^ (0x8408 if value & 1 else 0)
        table.append(value)
    return table


CHECK = _check_table()


def check_passes(data: bytes) -> bool:
    value = 0xFFFF
    for byte in data:
        value = value >> 8 ^ CHECK[(value ^ byte) & 0xFF]
    return value == GOOD_CHECK


@dataclass(frozen=True, slots=True)
class Heard:
    """What was sent while the signal was on air, one stretch after another."""

    iq: NDArray[np.complex64]
    hz: Floats  # the discriminator output
    stretches: list[tuple[int, int]]
    rate: int


def heard(channel: Channel, seconds: float, shortest_s: float) -> Heard:
    """The times on air, up to a number of seconds."""
    rate = channel.rate_hz
    pad = round(0.0015 * rate)
    on = channel.active[1:] & channel.active[:-1]
    edges = np.flatnonzero(np.diff(np.concatenate([[0], on.view(np.int8), [0]])))
    left = round(seconds * rate)
    parts, stretches, position, last = [], [], 0, 0
    for start, stop in edges.reshape(-1, 2).tolist():
        if stop - start < shortest_s * rate:
            continue
        first, end = max(last, start - pad), min(on.size, stop + pad)
        end = min(end, first + left)
        if end - first < 32:
            break
        parts.append(slice(first, end))
        stretches.append((position, position + end - first))
        position, last, left = position + end - first, end, left - (end - first)
    iq = np.concatenate([channel.iq[:0], *(channel.iq[part] for part in parts)])
    hz = np.concatenate([channel.phase_step_hz[:0], *(channel.phase_step_hz[p] for p in parts)])
    return Heard(iq, hz, stretches, rate)


def to_rate[T: NDArray](values: T, from_hz: int, to_hz: int) -> T:
    common = math.gcd(from_hz, to_hz)
    return signal.resample_poly(values, to_hz // common, from_hz // common)


def level_between(values: Floats) -> float:
    """The middle between the high and the low values of a signal that has two levels."""
    middle = float(np.median(values))
    for _ in range(3):
        high = values > middle
        if high.all() or not high.any():
            break
        middle = (float(values[high].mean()) + float(values[~high].mean())) / 2
    return middle


def smooth(values: Floats, size: float) -> Floats:
    """Mean over a time that need not be a whole number of samples."""
    whole = int(size)
    part = (size - whole) / 2
    kernel = np.concatenate([[part], np.ones(whole), [part]]) / size
    return ndimage.convolve1d(values, kernel.astype(np.float32), mode="nearest")


def slices(values: Floats, stretches: list[tuple[int, int]], step: float) -> Iterator[Bits]:
    """The bits at each timing. The level that parts them is set anew for each stretch."""
    level = np.zeros(values.size, np.float32)
    for start, stop in stretches:
        level[start:stop] = level_between(values[start:stop])
    over = values - level
    count = int(values.size / step) - 1
    for timing in range(TIMINGS):
        at = (np.arange(count) + timing / TIMINGS) * step
        low = at.astype(np.int64)
        share = (at - low).astype(np.float32)
        yield (over[low] * (1 - share) + over[low + 1] * share > 0).astype(np.uint8)


def frames(levels: Bits, shortest: int, longest: int) -> Iterator[tuple[int, Bits, bytes]]:
    """Whole frames with a good check sequence: where the data starts, the bits, and the data.

    Lengths are in bytes and include the check sequence. A level that stays is a one, so a signal
    received upside down
    reads the same.
    """
    bits = np.concatenate([[0], 1 - (levels[1:] ^ levels[:-1])]).astype(np.uint8)
    yield from checked_frames(bits, shortest, longest)


def checked_frames(bits: Bits, shortest: int, longest: int) -> Iterator[tuple[int, Bits, bytes]]:
    """Check flags, bit stuffing and FCS on the bit stream after line decoding."""
    if bits.size < 16:
        return
    # byte[n] holds the eight bits that end at n, the newest on top, as HDLC sends them
    window = np.zeros(bits.size, np.uint8)
    for age in range(8):
        window[7:] |= bits[7 - age : bits.size - age] << (7 - age)
    flags = np.flatnonzero(window == 0x7E)
    if flags.size < 2:
        return
    stuffed = window >> 2 == 0x1F
    zeros = np.cumsum(stuffed)
    six = np.cumsum(window >> 2 == 0x3F)
    start, stop = flags[:-1], flags[1:] - 8
    size = stop - start - (zeros[stop] - zeros[start])
    good = (stop > start) & (size % 8 == 0) & (size >= 8 * shortest) & (size <= 8 * longest)
    good &= six[flags[1:] - 2] == six[start]
    good &= ~stuffed[stop + 1]  # The first zero of the closing flag belongs to the flag.
    for a, b in zip(start[good].tolist(), stop[good].tolist(), strict=True):
        kept = bits[a + 1 : b + 1][~stuffed[a + 1 : b + 1]]
        data = np.packbits(kept, bitorder="little").tobytes()
        if check_passes(data):
            yield a + 1, bits, data[:-2]


def unique(found: Iterable[tuple[float, bytes]], apart: float) -> list[bytes]:
    """The same frame is read at several timings; count it once."""
    out: list[tuple[float, bytes]] = []
    for at, data in sorted(found):
        if not any(data == other and at - then < apart for then, other in out[-4:]):
            out.append((at, data))
    return [data for _, data in out]


# AIS

# Bits in each message, from the tables of M.1371-6 annex 7: one length, or a range in whole bytes.
AIS_BITS: Mapping[int, tuple[int, ...] | range] = {
    **dict.fromkeys((1, 2, 3, 4, 9, 11, 18, 22), (168,)),
    5: (424,),
    6: range(88, 1009, 8),
    7: (72, 104, 136, 168),
    8: range(56, 1009, 8),
    10: (72,),
    12: range(72, 1009, 8),
    13: (72, 104, 136, 168),
    14: range(40, 1009, 8),
    15: (88, 112, 160),
    16: (96, 144),
    17: range(80, 817, 8),
    19: (312,),
    20: (72, 104, 136, 160),
    21: range(272, 361, 8),
    23: (160,),
    24: (160, 168),
    25: range(40, 169, 8),
    26: range(56, 1065, 8),
    27: (96,),
}
AIS_POSITION = {1, 2, 3, 4, 9, 11, 18, 19, 21, 27}
AIS_NAME = {5: 112, 19: 143, 21: 43, 24: 40}  # first bit of the name, which has 20 characters
AIS_TEXT = {12: 72, 14: 40}  # first bit of the text, which runs to the end


def ais_text(data: bytes, first: int, characters: int | None) -> str:
    bits = np.unpackbits(np.frombuffer(data, np.uint8))[first:]
    count = bits.size // 6 if characters is None else min(characters, bits.size // 6)
    codes = bits[: count * 6].reshape(-1, 6) @ np.array([32, 16, 8, 4, 2, 1])
    text = "".join(chr(code + 64) if code < 32 else chr(code) for code in codes.tolist())
    return text.split("@")[0].rstrip()


def ais_content(data: bytes) -> str:
    kind = data[0] >> 2
    if kind == 24 and data[4] & 0x03:  # part B holds no name
        return ""
    if kind in AIS_NAME:
        return ais_text(data, AIS_NAME[kind], 20)
    if kind in AIS_TEXT:
        return ais_text(data, AIS_TEXT[kind], None)
    return ""


SAMPLES = 4  # in a bit, for AIS
BLOCK = 5  # bits looked at together


def ais_patterns() -> NDArray[np.complex64]:
    """The waveforms of five bits, one in each column, for half of the 32 cases.

    The other half are their mirror images.

    GMSK with a bandwidth-time product of 0.4 and a modulation index of 0.5, so 2400 Hz either way.
    """
    fine = 16 * SAMPLES
    sigma = fine * np.sqrt(np.log(2)) / (2 * np.pi * 0.4)
    out = []
    for value in range(2 ** (BLOCK - 1)):
        levels = [2.0 * (value >> place & 1) - 1 for place in range(BLOCK)]
        steps = ndimage.gaussian_filter1d(np.repeat([0.0, *levels, 0.0], fine), sigma)
        phase = np.cumsum(steps) * np.pi / 2 / fine
        out.append(np.exp(1j * phase[fine + 8 :: 16][: BLOCK * SAMPLES]))
    return np.array(out, np.complex64).T


PATTERNS = ais_patterns()
MIDDLE = np.array([bool(value >> BLOCK // 2 & 1) for value in range(2 ** (BLOCK - 1))])


def ais_bits(iq: NDArray[np.complex64]) -> Iterator[Bits]:
    """Each bit is taken from the pattern of five that fits best around it, whatever its phase.

    Against reading the discriminator, this halves the power that a good frame needs.
    """
    windows = np.lib.stride_tricks.sliding_window_view(iq, BLOCK * SAMPLES)
    real, imag = windows.real @ PATTERNS.real, windows.imag @ PATTERNS.imag
    cross, other = windows.imag @ PATTERNS.real, windows.real @ PATTERNS.imag
    straight = (real + imag) ** 2 + (cross - other) ** 2
    mirrored = (real - imag) ** 2 + (cross + other) ** 2
    one = np.maximum(straight[:, MIDDLE].max(1), mirrored[:, ~MIDDLE].max(1))
    zero = np.maximum(straight[:, ~MIDDLE].max(1), mirrored[:, MIDDLE].max(1))
    bits = (one > zero).astype(np.uint8)
    for timing in range(SAMPLES):
        yield bits[timing::SAMPLES]


class Ais:
    name = "ais"
    version = 2
    scope: Literal["channel"] = "channel"
    types = ("ais",)
    needs = ()
    facts: Mapping[str, Fact] = {"frames": FRAMES, "carries": CARRIES}

    def wants(self, candidate: Candidate) -> bool:
        return 4_000 <= candidate.width_hz <= 40_000 and candidate.on_air_s >= 0.01

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        on_air = heard(subject, 6.0, 0.012)
        step = on_air.rate / 9600
        if on_air.hz.size < 100 * step:
            return
        values = smooth(np.clip(on_air.hz, -8000, 8000), step)
        offset = np.zeros(values.size)
        for start, stop in on_air.stretches:
            offset[start:stop] = level_between(values[start:stop])
        turn = np.exp(-2j * np.pi / on_air.rate * np.cumsum(offset)).astype(np.complex64)
        iq = to_rate(on_air.iq * turn, on_air.rate, 9600 * SAMPLES)
        found = []
        for levels in ais_bits(iq):
            for at, bits, data in frames(levels, 12, 135):
                if self.trained(bits, at) and 8 * len(data) in AIS_BITS.get(data[0] >> 2, ()):
                    found.append((float(at), data))
        good = unique(found, 8)
        if not good:
            return
        position = sum(data[0] >> 2 in AIS_POSITION for data in good)
        yield Evidence(
            "ais",
            Certainty.DECODED,
            score_count(len(good), 1),
            {"frames": len(good), "carries": "position" if 2 * position >= len(good) else "data"},
            content=tuple(dict.fromkeys(filter(None, map(ais_content, good)))),
        )

    @staticmethod
    def trained(bits: Bits, at: int) -> bool:
        """The 16 bits before the start flag alternate, with at most one error."""
        before = bits[max(0, at - 24) : at - 8]
        if before.size < 16:
            return False
        wrong = int(np.count_nonzero(before[::2])) + int(np.count_nonzero(before[1::2] == 0))
        return min(wrong, 16 - wrong) <= 1


# AX.25

LETTERS = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
APRS_KINDS = frozenset(b"\x1c\x1d!#$%&'()*+,./:;<=>?@T[_`{}") - frozenset(b"(&+.")
APRS_POSITION = frozenset(b"\x1c\x1d!/=@'`;)")
UI = 0x03
NO_LAYER_3 = 0xF0


@dataclass(frozen=True, slots=True)
class Packet:
    path: str
    control: int
    pid: int | None
    info: bytes

    @property
    def aprs(self) -> bool:
        ui = self.control & 0xEF == UI and self.pid == NO_LAYER_3
        return ui and self.info[:1] != b"" and self.info[0] in APRS_KINDS

    @property
    def text(self) -> str:
        words = self.info.decode("ascii", "replace")
        return f"{self.path}: " + "".join(c if c.isprintable() else "." for c in words)


def parse_ax25(data: bytes) -> Packet | None:
    """None unless there are 2 to 10 well formed addresses, the last one marked as the last."""
    names = []
    for start in range(0, min(len(data) - 7, 70), 7):
        part = data[start : start + 7]
        name = bytes(byte >> 1 for byte in part[:6])
        if any(byte & 1 for byte in part[:6]):
            return None
        call = name.rstrip(b" ")
        if not call or not LETTERS.issuperset(call):
            return None
        ssid = part[6] >> 1 & 0x0F
        names.append(call.decode("ascii") + (f"-{ssid}" if ssid else ""))
        if part[6] & 1:
            break
    else:
        return None
    if len(names) < 2:
        return None
    rest = data[7 * len(names) :]
    control = rest[0]
    if control & 1 == 0 or control & 0xEF == UI:  # only these two carry a protocol number
        if len(rest) < 2:
            return None
        return Packet(">".join([names[1], names[0], *names[2:]]), control, rest[1], rest[2:])
    return Packet(">".join([names[1], names[0], *names[2:]]), control, None, rest[1:])


def packets(streams: Iterable[Bits]) -> list[Packet]:
    found = [(float(at), data) for bits in streams for at, _, data in frames(bits, 17, 400)]
    return [packet for data in unique(found, 8) if (packet := parse_ax25(data))]


def evidence(type_id: str, heard_: list[Packet], carries: str) -> Evidence:
    return Evidence(
        type_id,
        Certainty.DECODED,
        score_count(len(heard_), 1),
        {"frames": len(heard_), "carries": carries},
        content=tuple(dict.fromkeys(packet.text for packet in heard_)),
    )


def carried(heard_: list[Packet]) -> str:
    return "data" if any(packet.info for packet in heard_) else "control"


@lru_cache(maxsize=32)
def _passband(rate: int, baud: int) -> Floats:
    # The two tones plus the modulation sidebands. Four bit periods keep
    # the transition width in proportion at both input rates.
    edges = (500, 2900) if baud == 1200 else (1400, 2000)
    return signal.firwin(2 * round(2 * rate / baud) + 1, edges, fs=rate, pass_zero=False).astype(
        "f4"
    )


def afsk(
    hz: Floats,
    rate: int,
    baud: int,
    stretches: list[tuple[int, int]],
    *,
    tones_hz: tuple[int, int] | None = None,
    min_rate: int = 12000,
) -> Iterator[Bits]:
    """Measure both the tone power and its reference in the same audio band."""
    if rate <= 2 * (2900 if baud == 1200 else 2000):
        return
    # Decimate only after filtering and map the bounds to the new sample clock.
    stride = max(1, rate // min_rate)
    filtered = signal.oaconvolve(hz, _passband(rate, baud), mode="same")[::stride]
    one, zero = tones_hz or ((1200, 2200) if baud == 1200 else (1600, 1800))
    # Express each frequency at the original clock. This keeps the
    # oscillator period exact even for a stride of three at 25 kS/s.
    values = tones(filtered, rate, one * stride, zero * stride, baud * stride)
    if values is not None:
        bounds = [(a // stride, (b + stride - 1) // stride) for a, b in stretches if a < b]
        yield from slices(values, bounds, rate / stride / baud)


@lru_cache(maxsize=32)
def _baseband(step: float) -> Floats:
    # Keep DC and the raised-cosine transition either side of half the baud rate.
    return signal.firwin(2 * round(2 * step) + 1, 1.2 / step).astype("f4")


def direct(hz: Floats, step: float) -> Floats:
    """Low-pass direct FSK before estimating the decision level or fitting the sync."""
    return signal.convolve(hz, _baseband(step), mode="same")


def tones(hz: Floats, rate: float, one_hz: float, zero_hz: float, baud: float) -> Floats | None:
    """Strength of one tone less that of the other over a bit, or None when neither is there.

    Each is measured against its own strongest, because radios often send or receive the higher tone
    louder or weaker.
    """
    if not hz.size:
        return None
    strength = []
    for tone in (one_hz, zero_hz):
        # Repeat one exact period at integer rates. Fractional sample
        # rates need the full oscillator to avoid a phase jump.
        period = hz.size
        if float(rate).is_integer() and float(tone).is_integer():
            period = min(period, int(rate) // math.gcd(int(rate), int(tone)))
        turn = np.exp(-2j * np.pi * tone / rate * np.arange(period)).astype(np.complex64)
        mixed = hz * np.tile(turn, math.ceil(hz.size / period))[: hz.size]
        size = rate / baud
        strength.append(np.hypot(smooth(mixed.real, size), smooth(mixed.imag, size)))
    # a pure tone of size 1 gives 0.5 here and has a mean square of 0.5
    power = float(np.mean(strength[0] ** 2 + strength[1] ** 2)) * 2
    if power < 0.3 * float(np.var(hz)):
        return None
    top = [max(float(np.percentile(part, 90)), 1e-9) for part in strength]
    return strength[0] / top[0] - strength[1] / top[1]


class Packet1200:
    name = "ax25-1200"
    version = 3
    scope: Literal["channel"] = "channel"
    types = ("ax25-1200", "aprs")
    needs = ()
    facts: Mapping[str, Fact] = {"frames": FRAMES, "carries": CARRIES}

    def wants(self, candidate: Candidate) -> bool:
        return 4_000 <= candidate.width_hz <= 40_000 and candidate.on_air_s >= 0.1

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        on_air = heard(subject, 12.0, 0.1)
        if on_air.hz.size < 0.1 * on_air.rate:
            return
        found = packets(afsk(np.clip(on_air.hz, -8000, 8000), on_air.rate, 1200, on_air.stretches))
        aprs = [packet for packet in found if packet.aprs]
        other = [packet for packet in found if not packet.aprs]
        if other:
            yield evidence("ax25-1200", other, carried(other))
        if aprs:
            position = sum(packet.info[0] in APRS_POSITION for packet in aprs)
            yield evidence("aprs", aprs, "position" if 2 * position >= len(aprs) else "data")


class Packet9600:
    name = "ax25-9600"
    version = 3
    scope: Literal["channel"] = "channel"
    types = ("ax25-9600",)
    needs = ()
    facts: Mapping[str, Fact] = {"frames": FRAMES, "carries": CARRIES}

    def wants(self, candidate: Candidate) -> bool:
        return 5_000 <= candidate.width_hz <= 50_000 and candidate.on_air_s >= 0.02

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        on_air = heard(subject, 6.0, 0.02)
        step = on_air.rate / 9600
        if step <= 1.2 or on_air.hz.size < 160 * step:
            return
        values = direct(np.clip(on_air.hz, -10_000, 10_000), step)
        found = packets(map(self.unscramble, slices(values, on_air.stretches, step)))
        if found:
            yield evidence("ax25-9600", found, carried(found))

    @staticmethod
    def unscramble(bits: Bits) -> Bits:
        out = bits.copy()
        out[17:] ^= bits[5:-12] ^ bits[:-17]
        return out


DETECTORS = (Ais(), Packet1200(), Packet9600())
