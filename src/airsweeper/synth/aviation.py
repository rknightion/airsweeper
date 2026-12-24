"""Aviation signals: ACARS, VDL Mode 2, VOR, ILS, DME and UAT.

Built from ICAO Annex 10 volume I (VOR 3.3, ILS 3.1, DME 3.5) and volume III (UAT chapter 12), ETSI
EN 301 841-1 (VDL Mode 2 burst and modulation) and ARINC 618 (ACARS character format). The bit order
of ACARS and the VDL Mode 2 header code and scrambler were read as facts from the open decoders
acarsdec and dumpvdl2.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, gfsk, random_bits, shape, unit

TEXT = "TEST1"
AIRCRAFT = ".TEST1A"
FLIGHT = "ZZ0001"
IDENT = "TST"
MORSE = {"T": "-", "S": "...", "E": "."}
LETTERS = np.frombuffer(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ./-", np.uint8)


def _lsb_first(values: bytes) -> Bits:
    return np.unpackbits(np.frombuffer(values, np.uint8), bitorder="little")


def _reflected_crc(data: bytes, start: int, invert: bool) -> bytes:
    """CRC-16 with the CCITT polynomial, bits in transmission order, low byte first."""
    value = crc(_lsb_first(data), 0x1021, 16, start) ^ (0xFFFF if invert else 0)
    return np.packbits(bits_of(value, 16), bitorder="little").tobytes()


def _starts(rng: np.random.Generator, lengths: Sequence[int], count: int) -> list[int]:
    """Places for bursts in count samples: in order, apart, with random gaps. Bursts that do not fit
    are left out.
    """
    kept, used = 0, 0
    for length in lengths:
        if used + length > count and kept:
            break
        used += length
        kept += 1
    spare = max(0, count - used)
    gaps = np.sort(rng.random(kept)) * spare
    before = np.concatenate([[0], np.cumsum(lengths[:kept])[:-1]])
    return [int(g + b) for g, b in zip(gaps, before, strict=True)]


# ACARS --------------------------------------------------------------------------------------------

ACARS_RATE = 48_000
ACARS_DEPTH = 0.8


def _odd_parity(text: bytes) -> bytes:
    return bytes(c | (0x80 if c.bit_count() % 2 == 0 else 0) for c in text)


def _acars_burst(rng: np.random.Generator) -> IQ:
    words = bytes(rng.choice(LETTERS, int(rng.integers(20, 90))))
    text = f"M01A{FLIGHT}{TEXT} ".encode() + words
    block = b"2" + AIRCRAFT.encode() + b"\x15" + b"H1" + b"1" + b"\x02" + text + b"\x03"
    block = _odd_parity(block)
    start = b"\xff" * 16 + _odd_parity(b"+*\x16\x16\x01")
    bits = _lsb_first(start + block + _reflected_crc(block, 0, invert=False) + b"\x7f")
    # 2,400 Hz for a bit equal to the one before it, 1,200 Hz for a change
    same = np.concatenate([[True], bits[1:] == bits[:-1]])
    sps = ACARS_RATE // 2400
    tone = np.repeat(np.where(same, 2400.0, 1200.0), sps)
    phase = 2 * np.pi * np.cumsum(tone) / ACARS_RATE
    sign = 1 if rng.random() < 0.5 else -1
    audio = np.concatenate([np.zeros(sps * 12), sign * np.sin(phase), np.zeros(sps * 4)])
    return (1 + ACARS_DEPTH * audio).astype(np.complex64)


def acars(rng: np.random.Generator, seconds: float) -> IQ:
    out = np.zeros(round(seconds * ACARS_RATE), np.complex64)
    bursts = [_acars_burst(rng) for _ in range(max(1, round(1.2 * seconds)))]
    for first, burst in zip(_starts(rng, [b.size for b in bursts], out.size), bursts, strict=False):
        part = burst[: out.size - first]
        out[first : first + part.size] = part
    return unit(out)


# Reed-Solomon code shared by VDL Mode 2 and UAT ---------------------------------------------------


def _field() -> tuple[list[int], list[int]]:
    exp, log = [0] * 510, [0] * 256
    value = 1
    for power in range(255):
        exp[power] = exp[power + 255] = value
        log[value] = power
        value <<= 1
        if value & 0x100:
            value ^= 0x187  # x^8 + x^7 + x^2 + x + 1
    return exp, log


EXP, LOG = _field()


def _times(a: int, b: int) -> int:
    return EXP[LOG[a] + LOG[b]] if a and b else 0


def rs_parity(data: bytes, count: int) -> bytes:
    """Parity of a systematic code whose generator has the roots 120 to 119 + count."""
    generator = [1]
    for root in range(120, 120 + count):
        longer = [*generator, 0]
        for i, value in enumerate(generator):
            longer[i + 1] ^= _times(value, EXP[root])
        generator = longer
    rest = [0] * count
    for byte in data:
        lead = byte ^ rest[0]
        rest = [*rest[1:], 0]
        for i in range(count):
            rest[i] ^= _times(lead, generator[i + 1])
    return bytes(rest)


# VDL Mode 2 ---------------------------------------------------------------------------------------

VDL_BAUD = 10_500
VDL_SPS = 8
# phase changes of the unique word in eighths of a turn
VDL_UNIQUE = (0, 3, 2, 4, 0, 1, 6, 4, 1, 7, 2, 5, 6, 5, 7, 3)
VDL_TURN = {0: 0, 1: 1, 3: 2, 2: 3, 6: 4, 7: 5, 5: 6, 4: 7}  # three bits to eighths of a turn


def _vdl_header_code() -> NDArray[np.uint8]:
    """Which of the 20 header bits each of the 5 check bits covers."""
    rows = (
        "00000000111111111111",
        "00111111000011111111",
        "11000111001100001111",
        "11011011010100110011",
        "01101001111001010101",
    )
    return np.array([[int(c) for c in row] for row in rows], np.uint8)


def _scramble(bits: Bits) -> Bits:
    """Generator x^15 + x + 1, started with 110 1001 0101 1001."""
    state = 0x6959
    out = bits.copy()
    for i in range(bits.size):
        bit = (state ^ (state >> 14)) & 1
        state = (state >> 1) | (bit << 14)
        out[i] ^= bit
    return out


def _stuff(bits: Bits) -> Bits:
    out: list[int] = []
    ones = 0
    for bit in bits.tolist():
        out.append(bit)
        ones = ones + 1 if bit else 0
        if ones == 5:
            out.append(0)
            ones = 0
    return np.array(out, np.uint8)


def _vdl_bits(rng: np.random.Generator) -> Bits:
    body = rng.bytes(9) + TEXT.encode() + rng.bytes(int(rng.integers(10, 330)))
    body += _reflected_crc(body, 0xFFFF, invert=True)
    flag = _lsb_first(b"\x7e")
    frame = np.concatenate([flag, _stuff(_lsb_first(body)), flag])
    octets = np.packbits(frame, bitorder="little").tobytes()
    blocks = [octets[i : i + 249] for i in range(0, len(octets), 249)]
    checks = []
    for block in blocks:
        sent = 6 if len(block) >= 68 else 4 if len(block) >= 31 else 2 if len(block) >= 3 else 0
        checks.append(rs_parity(block.ljust(249, b"\0"), 6)[:sent])
    mixed = bytearray()
    for part, width in ((blocks, 249), (checks, 6)):
        for column in range(width):
            mixed += bytes(row[column] for row in part if column < len(row))
    header = np.concatenate([np.zeros(3, np.uint8), bits_of(frame.size, 17)[::-1]])
    check = (_vdl_header_code() @ header % 2).astype(np.uint8)
    bits = np.concatenate([header, check, _lsb_first(bytes(mixed))])
    return np.concatenate([_scramble(bits), np.zeros(-bits.size % 3, np.uint8)])


def _raised_cosine(sps: int, alpha: float, span: int = 10) -> NDArray[np.float64]:
    t = np.arange(-span * sps // 2, span * sps // 2 + 1) / sps
    below = 1 - (2 * alpha * t) ** 2
    edge = np.isclose(below, 0)
    taps = np.sinc(t) * np.cos(np.pi * alpha * t) / np.where(edge, 1, below)
    taps[edge] = np.pi / 4 * np.sinc(1 / (2 * alpha))
    return taps


def _vdl_burst(rng: np.random.Generator) -> IQ:
    triples = _vdl_bits(rng).reshape(-1, 3) @ np.array([4, 2, 1])
    turns = [0] * 5 + list(VDL_UNIQUE) + [VDL_TURN[int(t)] for t in triples]
    symbols = np.exp(2j * np.pi * (np.cumsum(turns) / 8 + rng.random()))
    symbols[:4] *= np.array([0.1, 0.4, 0.7, 0.9])  # the transmitter comes up during five symbols
    symbols = np.concatenate([np.zeros(5), symbols, np.zeros(5)])
    return shape(symbols, VDL_SPS, _raised_cosine(VDL_SPS, 0.6)).astype(np.complex64)


def vdl2(rng: np.random.Generator, seconds: float) -> IQ:
    out = np.zeros(round(seconds * VDL_BAUD * VDL_SPS), np.complex64)
    bursts = [_vdl_burst(rng) for _ in range(max(2, round(4 * seconds)))]
    for first, burst in zip(_starts(rng, [b.size for b in bursts], out.size), bursts, strict=False):
        part = burst[: out.size - first]
        out[first : first + part.size] = part
    return unit(out)


# VOR and ILS --------------------------------------------------------------------------------------

NAV_RATE = 48_000


def _ident(
    rng: np.random.Generator, count: int, tone_hz: float = 1020, identifier: str = IDENT
) -> NDArray[np.float64]:
    """Morse on 1,020 Hz, dots of 0.12 s, sent again after at least two seconds, from a random point in the
    cycle.
    """
    keyed: list[int] = []
    for letter in identifier:
        for mark in MORSE[letter]:
            keyed += [1] * (3 if mark == "-" else 1) + [0]
        keyed += [0, 0]
    # Give short identifiers the same repeat cycle as the default.
    keyed += [0] * max(17, 37 - len(keyed))
    gate = np.repeat(np.array(keyed, float), round(0.12 * NAV_RATE))
    gate = np.roll(gate, int(rng.integers(gate.size)))
    gate = np.resize(gate, count)
    return gate * np.sin(2 * np.pi * tone_hz * np.arange(count) / NAV_RATE)


def vor(rng: np.random.Generator, seconds: float) -> IQ:
    count = round(seconds * NAV_RATE)
    turn = 2 * np.pi * np.arange(count) / NAV_RATE
    reference = 16 * np.sin(30 * turn)  # 480 Hz of deviation at 30 Hz
    audio = 0.3 * np.cos(9960 * turn + reference)
    audio += 0.3 * np.sin(30 * turn + 2 * np.pi * rng.random())
    audio += 0.1 * _ident(rng, count)
    return unit(1 + audio + 0j)


def ils_tones(
    rng: np.random.Generator,
    seconds: float,
    depth: float,
    difference: float,
    ident: float,
    tone_hz: float = 1020,
    identifier: str = IDENT,
) -> IQ:
    """A carrier with 90 and 150 Hz. depth is the mean depth of the two, difference what sets them
    apart.
    """
    count = round(seconds * NAV_RATE)
    turn = 2 * np.pi * (np.arange(count) / NAV_RATE + rng.random())
    audio = (depth + difference / 2) * np.sin(90 * turn)
    audio += (depth - difference / 2) * np.sin(150 * turn)
    return unit(1 + audio + ident * _ident(rng, count, tone_hz, identifier) + 0j)


def ils(rng: np.random.Generator, seconds: float) -> IQ:
    return ils_tones(rng, seconds, 0.2, float(rng.uniform(-0.15, 0.15)), 0.1)


# DME ----------------------------------------------------------------------------------------------

DME_RATE = 4_800_000


def dme(rng: np.random.Generator, seconds: float) -> IQ:
    """The ground station of an X or Y channel: 2,700 pulse pairs a second at random times."""
    count = round(seconds * DME_RATE)
    gap = 12e-6 if rng.random() < 0.5 else 30e-6
    waits = 60e-6 + rng.exponential(1 / 2700 - 60e-6, round(2700 * seconds * 1.2) + 10)
    times = np.cumsum(waits)
    times = times[times < seconds - 60e-6]
    sigma = 3.5e-6 / (2 * np.sqrt(2 * np.log(2)))  # 3.5 us between the half-amplitude points
    reach = round(6e-6 * DME_RATE)
    out = np.zeros(count, np.float32)
    for middle in np.concatenate([times + 10e-6, times + 10e-6 + gap]):
        centre = round(middle * DME_RATE)
        place = np.arange(max(0, centre - reach), min(count, centre + reach + 1))
        out[place] += np.exp(-0.5 * ((place / DME_RATE - middle) / sigma) ** 2)
    return unit(out.astype(np.complex64))


# UAT ----------------------------------------------------------------------------------------------

UAT_BAUD = 25e6 / 24
UAT_SPS = 6
UAT_AIR = 0b111010101100110111011010010011100010
UAT_GROUND = 0b000101010011001000100101101100011101


def _uat_air(rng: np.random.Generator) -> Bits:
    long = rng.random() < 0.5
    size, checks = (34, 14) if long else (18, 12)
    kind = int(rng.integers(1, 7)) if long else 0
    data = bytes([kind << 3]) + rng.bytes(size - 1)
    return np.concatenate([bits_of(UAT_AIR, 36), _msb_first(data + rs_parity(data, checks))])


def _uat_ground(rng: np.random.Generator) -> Bits:
    data = rng.bytes(8) + TEXT.encode() + rng.bytes(432 - 8 - len(TEXT))
    rows = [data[i : i + 72] + rs_parity(data[i : i + 72], 20) for i in range(0, 432, 72)]
    mixed = bytes(row[column] for column in range(92) for row in rows)
    return np.concatenate([bits_of(UAT_GROUND, 36), _msb_first(mixed)])


def _msb_first(values: bytes) -> Bits:
    return np.unpackbits(np.frombuffer(values, np.uint8))


def uat(rng: np.random.Generator, seconds: float) -> IQ:
    rate = UAT_BAUD * UAT_SPS
    out = np.zeros(round(seconds * rate), np.complex64)
    messages = [_uat_air(rng) for _ in range(max(6, round(20 * seconds)))]
    messages += [_uat_ground(rng) for _ in range(max(1, round(3 * seconds)))]
    order = rng.permutation(len(messages))
    bursts = []
    for index in order:
        padded = np.concatenate([random_bits(rng, 4), messages[index], random_bits(rng, 4)])
        bursts.append(gfsk(padded, UAT_SPS, rate, 312_500, 1.0))
    for first, burst in zip(_starts(rng, [b.size for b in bursts], out.size), bursts, strict=False):
        part = burst[: out.size - first]
        out[first : first + part.size] = part
    return unit(out)


GENERATORS = (
    Generator(
        "acars",
        ACARS_RATE,
        6_500,
        (129_000_000, 136_900_000),
        acars,
        min_seconds=2.0,
        markers=(TEXT, AIRCRAFT, AIRCRAFT[1:], FLIGHT),
    ),
    Generator(
        "vdl2",
        VDL_BAUD * VDL_SPS,
        14_000,
        (136_600_000, 136_975_000),
        vdl2,
        min_seconds=2.0,
        markers=(TEXT,),
    ),
    Generator(
        "vor", NAV_RATE, 20_940, (112_000_000, 117_950_000), vor, min_seconds=1.0, markers=(IDENT,)
    ),
    # the width includes the ident tone; the 90 and 150 Hz tones alone take 300 Hz
    Generator(
        "ils", NAV_RATE, 2_100, (108_100_000, 111_950_000), ils, min_seconds=1.0, markers=(IDENT,)
    ),
    # stations sit on whole MHz, which a range cannot say, so one channel stands for all
    Generator("dme", DME_RATE, 390_000, (1_003_000_000, 1_003_000_000), dme, min_seconds=1.0),
    Generator(
        "uat",
        UAT_BAUD * UAT_SPS,
        1_300_000,
        (978_000_000, 978_000_000),
        uat,
        min_seconds=1.0,
        markers=(TEXT,),
    ),
)
