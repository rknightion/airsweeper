"""TETRA voice plus data, from ETSI EN 300 392-2 V3.8.1.

Modulation is clause 5, channel coding clause 8, bursts and training sequences clause 9.4.4, and the place of the
synchronisation burst in the multiframe clause 9.5.2. The synchronisation block is coded in full. The other blocks hold
random bits, which is what scrambled traffic looks like from outside.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, random_bits, rrc_taps, unit

SPS = 4
SYMBOL_RATE = 18_000
RATE = SPS * SYMBOL_RATE
SLOT = 255  # symbols

NORMAL_1 = "1101000011101001110100"
NORMAL_2 = "0111101001000011011110"
NORMAL_3 = "1011011100000110101101"
EXTENDED = "100111010000111010011101000011"
SYNC = "11000001100111001110100111000001100111"
FREQUENCY = "1" * 8 + "0" * 64 + "1" * 8
TAIL = "1100"

COUNTRY = 999  # set aside by the ITU for private networks
NETWORK = 13579

# phase change in units of 45 degrees, by first and second bit (table 5.1)
TURNS = np.array([[1, 3], [-1, -3]])
PAIRS = {1: (0, 0), 3: (0, 1), -1: (1, 0), -3: (1, 1)}


def _bits(text: str) -> Bits:
    return np.array([int(c) for c in text], np.uint8)


def _turns(bits: Bits) -> NDArray[np.int64]:
    pairs = bits.reshape(-1, 2)
    return TURNS[pairs[:, 0], pairs[:, 1]]


def _scrambling(count: int, seed: int = 3) -> Bits:
    """The sequence for the synchronisation block, where the colour code counts as zero (8.2.5.2)."""
    taps = (1, 2, 4, 5, 7, 8, 10, 11, 12, 16, 22, 23, 26, 32)
    past = [(seed >> i) & 1 for i in range(32)]  # p(-31), p(-30), p(-29) ... p(0)
    for _ in range(count):
        past.append(sum(past[-t] for t in taps) % 2)
    return np.array(past[32:], np.uint8)


def _sync_block(colour: int, slot: int, frame: int, multiframe: int) -> Bits:
    """The 120 coded bits of the broadcast synchronisation channel (8.3.1.2)."""
    fields = ((1, 4), (colour, 6), (slot, 2), (frame, 5), (multiframe, 6), (0, 2), (0, 3), (0, 3))
    cell = ((COUNTRY, 10), (NETWORK, 14), (0, 2), (0, 2), (1, 1))
    data = np.concatenate([bits_of(value, size) for value, size in fields + cell])
    check = crc(data, 0x1021, 16, 0xFFFF) ^ 0xFFFF
    padded = np.concatenate([data, bits_of(check, 16), np.zeros(4, np.uint8)])
    past = np.concatenate([np.zeros(4, np.uint8), padded]).astype(int)
    coded = []
    for k in range(80):
        now, d1, d2, d3, d4 = past[k + 4 :: -1][:5]
        coded.append((now + d1 + d4) % 2)
        if k % 2 == 0:  # the puncturing keeps the second polynomial for every other bit
            coded.append((now + d2 + d3 + d4) % 2)
    mixed = np.zeros(120, np.uint8)
    for i in range(1, 121):
        mixed[(11 * i) % 120] = coded[i - 1]
    return mixed ^ _scrambling(120)


def _adjust(turns: NDArray[np.int64], place: int, first: int, last: int) -> None:
    """Fill in a phase adjustment symbol (9.4.4.3.6). Places count from 1, as in table 9.15."""
    total = -int(turns[first - 1 : last].sum()) % 8
    turns[place - 1] = total if total < 4 else total - 8


def _down_slot(
    rng: np.random.Generator,
    block: Bits | None,
    info: Bits | None = None,
    normal: Bits | None = None,
) -> NDArray[np.int64]:
    edge = _bits(NORMAL_3)
    hole = np.zeros(2, np.uint8)
    if block is None:
        training = _bits(NORMAL_1 if rng.random() < 0.5 else NORMAL_2)
        middle = [random_bits(rng, 230), training, random_bits(rng, 232)]
        if normal is not None:
            middle[0][:216] = normal[:216]
            middle[1] = _bits(NORMAL_1 if len(normal) == 432 else NORMAL_2)
            if len(normal) == 432:
                middle[2][16:] = normal[216:]
        border = 122
    else:
        middle = [_bits(FREQUENCY), block, _bits(SYNC), random_bits(rng, 246)]
        if info is not None:
            middle[-1][30:] = info
        border = 108
    turns = _turns(np.concatenate([edge[10:], hole, *middle, hole, edge[:10]]))
    _adjust(turns, 7, 8, border)
    _adjust(turns, 250, border + 1, 249)
    return turns


def make_down(
    rng: np.random.Generator,
    seconds: float,
    *,
    sysinfo: bool = False,
    broadcast: Bits | None = None,
) -> IQ:
    count = round(seconds * RATE)
    slots = count // (SLOT * SPS) + 3
    colour = int(rng.integers(1, 64))
    start = int(rng.integers(0, 60 * 18 * 4))
    turns = []
    normal = signalling(broadcast, colour) if broadcast is not None else None
    for n in range(start, start + slots):
        slot, frame, multiframe = n % 4 + 1, n // 4 % 18 + 1, n // 72 % 60 + 1
        block = None
        if frame == 18 and (multiframe + slot) % 4 == 3:
            block = _sync_block(colour, slot - 1, frame, multiframe)
        turns.append(
            _down_slot(
                rng,
                block,
                _sysinfo(colour) if sysinfo and block is not None else None,
                normal if slot == 2 else None,
            )
        )
    phase = np.cumsum(np.concatenate(turns)) % 8
    train = np.zeros(phase.size * SPS, np.complex128)
    train[::SPS] = np.exp(0.25j * np.pi * phase)
    iq = np.convolve(train, rrc_taps(SPS, 0.35, 16), mode="same")
    first = int(rng.integers(SPS * 16, SPS * SLOT))
    return unit(iq[first : first + count])


def _up_burst(rng: np.random.Generator, control: bool) -> NDArray[np.int64]:
    if control:
        parts = [random_bits(rng, 84), _bits(EXTENDED), random_bits(rng, 84)]
    else:
        training = _bits(NORMAL_1 if rng.random() < 0.8 else NORMAL_2)
        parts = [random_bits(rng, 216), training, random_bits(rng, 216)]
    return _turns(np.concatenate([_bits(TAIL), *parts, _bits(TAIL)]))


def make_up(rng: np.random.Generator, seconds: float) -> IQ:
    """One radio talking in its own slot, and now and then the start of a call from another."""
    count = round(seconds * RATE)
    out = np.zeros(count + 4 * SLOT * SPS, np.complex128)
    taps = rrc_taps(SPS, 0.35, 16)
    mine = int(rng.integers(0, 4))
    offset = int(rng.integers(0, SLOT * SPS))
    for n in range(count // (SLOT * SPS) + 1):
        slot, frame = n % 4, n // 4 % 18
        if slot == mine:
            control = frame == 17
        elif slot == (mine + 2) % 4 and rng.random() < 0.05:
            control = True
        else:
            continue
        # a control burst may take either half of a slot; the second half starts on a half symbol
        delay = 578 if control and rng.random() < 0.5 else 17 * SPS
        phase = np.cumsum(np.concatenate([[int(rng.integers(0, 8))], _up_burst(rng, control)]))
        train = np.zeros((phase.size - 1) * SPS + 1, np.complex128)
        train[::SPS] = np.exp(0.25j * np.pi * phase)
        burst = np.convolve(train, taps)
        at = offset + n * SLOT * SPS + delay - SPS - taps.size // 2
        skip = max(0, -at)
        burst = burst[skip:][: max(0, out.size - at - skip)]
        out[at + skip : at + skip + burst.size] += burst
    return unit(out[:count])


GENERATORS = (
    Generator(
        "tetra-down",
        RATE,
        21_000,
        (390_000_000, 395_000_000),
        make_down,
        min_seconds=1.0,
        markers=(str(NETWORK),),
    ),
    Generator("tetra-up", RATE, 21_000, (380_000_000, 385_000_000), make_up, min_seconds=1.0),
)


def _sysinfo(colour: int) -> Bits:
    data = np.zeros(124, np.uint8)
    data[:22] = np.concatenate([bits_of(8, 4), bits_of(123, 12), bits_of(4, 4), bits_of(1, 2)])
    data[82:96] = bits_of(1234, 14)
    data[118] = 1
    return signalling(data, colour)


def signalling(data: Bits, colour: int) -> Bits:
    check = crc(data, 0x1021, 16, 0xFFFF) ^ 0xFFFF
    padded = np.concatenate(
        [np.zeros(4, np.uint8), data, bits_of(check, 16), np.zeros(4, np.uint8)]
    )
    coded = []
    for k in range(4, len(padded)):
        coded.append(padded[k] ^ padded[k - 1] ^ padded[k - 4])
        if k % 2 == 0:
            coded.append(padded[k] ^ padded[k - 2] ^ padded[k - 3] ^ padded[k - 4])
    size = len(coded)
    stride = 101 if size == 216 else 103
    mixed = np.zeros(size, np.uint8)
    for i, bit in enumerate(coded, 1):
        mixed[stride * i % size] = bit
    return mixed ^ _scrambling(size, (COUNTRY << 22) | (NETWORK << 8) | (colour << 2) | 3)
