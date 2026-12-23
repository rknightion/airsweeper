"""GSM, GSM-R, LTE and NR base stations.

Standards: 3GPP TS 45.002 (GSM bursts and frames), 45.003 (channel coding), 45.004 (GMSK), 45.010
(slot lengths); TS 36.211 (LTE); TS 38.211 and 38.213 (NR).

What is real and what is random. GSM: the frequency correction, synchronisation, broadcast and dummy
bursts, with their checksums and coding, on a carrier that never stops; speech and data bursts hold
random bits. The bits of the synchronisation message are in plain order, not that of TS 44.018. LTE:
primary and secondary synchronisation signals and the reference signals of two antenna ports; NR:
one SS/PBCH block every 20 ms with its reference signals. All other cells are random points of the
constellation in resource blocks that come and go with the load, as control and user data look after
scrambling.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from scipy import fft

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, gfsk, random_bits, unit

# GSM ---------------------------------------------------------------------------------------------

GSM_BIT_HZ = 13e6 / 48
_SPS = 4
GSM_HZ = GSM_BIT_HZ * _SPS
_FRAME_BITS = 1250
_SLOTS = (
    0,
    157,
    313,
    469,
    625,
    782,
    938,
    1094,
)  # TS 45.010: slots 0 and 4 have 157 bits, others 156


def _bits(text: str) -> Bits:
    return np.array([int(c) for c in text if c in "01"], np.uint8)


# Table 5.2.3a, one row for each training sequence code
_TRAINING = tuple(
    _bits(row)
    for row in (
        "00100101110000100010010111",
        "00101101110111100010110111",
        "01000011101110100100001110",
        "01000111101101000100011110",
        "00011010111001000001101011",
        "01001110101100000100111010",
        "10100111110110001010011111",
        "11101111000100101110111100",
    )
)
# Table 5.2.5-3
_SYNC = _bits("1011100101100010000001000000111100101101010001010111011000011011")
# Clause 5.2.6
_DUMMY = _bits(
    "11111011011101100000101001001110000010010001000000011111000111000101110001011100010"
    "10111010010100011001100111001111010011111000100101111101010"
)


def _coded(info: Bits, polynomial: int, width: int) -> Bits:
    """Parity bits, tail bits and the rate 1/2 code 1 + D^3 + D^4, 1 + D + D^3 + D^4."""
    parity = bits_of(crc(info, polynomial, width) ^ ((1 << width) - 1), width)
    u = np.concatenate([np.zeros(4, np.uint8), info, parity, np.zeros(4, np.uint8)])
    now, one, three, four = u[4:], u[3:-1], u[1:-3], u[:-4]
    return np.stack([now ^ three ^ four, now ^ one ^ three ^ four], axis=1).ravel()


def _normal(data: Bits, training: Bits) -> Bits:
    """A normal burst; data is its 116 bits, stealing flags included."""
    tail = np.zeros(3, np.uint8)
    return np.concatenate([tail, data[:58], training, data[58:], tail])


def _block(rng: np.random.Generator, training: Bits) -> list[Bits]:
    """Four bursts that carry one message of 184 bits on the broadcast or a common channel."""
    coded = _coded(random_bits(rng, 184), 1 << 26 | 1 << 23 | 1 << 17 | 1 << 3 | 1, 40)
    k = np.arange(456)
    mixed = np.empty((4, 114), np.uint8)
    mixed[k % 4, 2 * ((49 * k) % 57) + (k % 8) // 4] = coded
    flags = np.ones(2, np.uint8)
    return [_normal(np.concatenate([m[:57], flags, m[57:]]), training) for m in mixed]


def _sync_burst(colour: int, frame: int) -> Bits:
    reduced = (frame % 51 - 1) // 10
    fields = ((colour, 6), (frame // 1326 % 2048, 11), (frame % 26, 5), (reduced, 3))
    e = _coded(np.concatenate([bits_of(v, n) for v, n in fields]), 0x175, 10)
    tail = np.zeros(3, np.uint8)
    return np.concatenate([tail, e[:39], _SYNC, e[39:], tail])


def _gmsk(bits: Bits) -> NDArray[np.complex64]:
    """A run of zeros or of ones turns the phase a quarter turn a bit, 67.7 kHz up."""
    changed = np.bitwise_xor(bits, np.concatenate([[1], bits[:-1]])).astype(np.uint8)
    return gfsk((1 - changed).astype(np.uint8), _SPS, GSM_HZ, GSM_BIT_HZ / 4, 0.3)


def gsm(rng: np.random.Generator, seconds: float, beacon: bool = True) -> IQ:
    """The beacon carrier of a cell, or a traffic carrier with some of its slots in use."""
    count = round(seconds * GSM_HZ)
    frames = count // (_FRAME_BITS * _SPS) + 2
    first = int(rng.integers(0, 2_715_648 - frames))
    colour = int(rng.integers(0, 64))
    training = _TRAINING[colour % 8]
    dummy = np.concatenate([np.zeros(3, np.uint8), _DUMMY, np.zeros(3, np.uint8)])
    busy = rng.random(8) < 0.6
    busy[int(rng.integers(1, 8))] = True
    stream = np.ones((frames, _FRAME_BITS), np.uint8)
    on = np.zeros((frames, _FRAME_BITS), np.float32)
    block: list[Bits] = []
    for row in range(frames):
        frame = first + row
        place = frame % 51
        for slot, start in enumerate(_SLOTS):
            burst = _normal(random_bits(rng, 116), training) if busy[slot] else dummy
            if beacon and slot == 0:
                if place == 50:
                    burst = dummy
                elif place % 10 == 0:
                    burst = np.zeros(148, np.uint8)
                elif place % 10 == 1:
                    burst = _sync_burst(colour, frame)
                else:
                    if (place % 10 - 2) % 4 == 0 or not block:
                        block = _block(rng, training)
                    burst = block.pop(0)
            stream[row, start : start + 148] = burst
            if beacon or busy[slot]:
                on[row, start : start + 148] = 1
    iq = _gmsk(stream.ravel())
    if not beacon:
        gate = np.repeat(on.ravel(), _SPS)
        ramp = np.hanning(2 * _SPS + 1).astype(np.float32)
        iq = iq * np.convolve(gate, ramp / ramp.sum(), mode="same")
    start = int(rng.integers(0, _FRAME_BITS * _SPS))
    return unit(iq[start : start + count])


# LTE and NR --------------------------------------------------------------------------------------


def _gold(seed: int, count: int) -> NDArray[np.int8]:
    """The pseudo-random sequence of TS 36.211 clause 7.2 and TS 38.211 clause 5.2.1."""
    total = 1600 + count
    one, two = np.zeros(total + 31, np.int8), np.zeros(total + 31, np.int8)
    one[0] = 1
    two[:31] = [(seed >> i) & 1 for i in range(31)]
    for n in range(0, total, 28):  # the newest bit depends on none of the 28 before it
        s = slice(n, min(n + 28, total))
        a, b = s.start, s.stop
        one[a + 31 : b + 31] = one[a + 3 : b + 3] ^ one[a:b]
        two[a + 31 : b + 31] = two[a + 3 : b + 3] ^ two[a + 2 : b + 2] ^ two[a + 1 : b + 1]
        two[a + 31 : b + 31] ^= two[a:b]
    return one[1600:total] ^ two[1600:total]


def _qpsk(bits: NDArray) -> NDArray[np.complex64]:
    pairs = 1.0 - 2.0 * bits.reshape(-1, 2).astype(np.float32)
    return ((pairs[:, 0] + 1j * pairs[:, 1]) / np.sqrt(2)).astype(np.complex64)


def _shift_register(taps: tuple[int, ...], start: tuple[int, ...], count: int) -> NDArray:
    """x(i + n) is the sum of x(i + t) for the taps t; n is the length of start."""
    x = list(start)
    while len(x) < count:
        x.append(sum(x[len(x) - len(start) + t] for t in taps) % 2)
    return np.array(x[:count])


def _load(
    rng: np.random.Generator, slots: int, symbols: int, blocks: int, share: float
) -> NDArray[np.complex64]:
    """Random cells in resource blocks that are in use for a slot at a time: slot, symbol,
    carrier."""
    size = (slots, symbols, blocks * 12)
    cells = np.zeros(size, np.complex64)
    for points in (2, 4, 8):
        levels = (2 * np.arange(points) - points + 1) / np.sqrt(2 * (points**2 - 1) / 3)
        chosen = np.repeat(rng.random((slots, 1, blocks)) < 1 / 3, 12, axis=2)
        i, q = levels[rng.integers(0, points, (2, *size))]
        cells = np.where(chosen | (cells == 0), (i + 1j * q).astype(np.complex64), cells)
    used = np.repeat(rng.random((slots, 1, blocks)) < share, 12, axis=2)
    return cells * used


def _modulate(cells: NDArray[np.complex64], numbers: NDArray, size: int, unit_: int) -> NDArray:
    """Time samples of rows of cells. numbers are the carriers; unit_ is samples per 2,048 units.

    The first prefix of every half millisecond is 160 units long and the others 144, before scaling.
    """
    slots, symbols, _ = cells.shape
    grid = np.zeros((slots, symbols, size), np.complex64)
    grid[:, :, numbers % size] = cells
    body = fft.ifft(grid, axis=2, overwrite_x=True) * np.float32(np.sqrt(size))
    short = 144 * size // 2048
    parts = []
    for symbol in range(symbols):
        guard = short + (16 * unit_ // 2048 if symbol == 0 else 0)
        parts += [body[:, symbol, size - guard :], body[:, symbol]]
    return np.concatenate(parts, axis=1).ravel()


LTE_HZ = 7_680_000
_LTE_BLOCKS = 25
_ROOTS = (25, 29, 34)


def _lte_primary(sector: int) -> NDArray[np.complex128]:
    n = np.arange(63)
    whole = np.exp(-1j * np.pi * _ROOTS[sector] * n * (n + 1) / 63)
    return np.delete(whole, 31)


def _lte_secondary(group: int, sector: int, later: bool) -> NDArray:
    start = (0, 0, 0, 0, 1)
    s = 1 - 2 * _shift_register((0, 2), start, 31)
    c = 1 - 2 * _shift_register((0, 3), start, 31)
    z = 1 - 2 * _shift_register((0, 1, 2, 4), start, 31)
    q = (group + (group // 30) * (group // 30 + 1) // 2) // 30
    m = group + q * (q + 1) // 2
    m0 = m % 31
    m1 = (m0 + m // 31 + 1) % 31
    a, b = (m1, m0) if later else (m0, m1)
    out = np.empty(62)
    out[0::2] = np.roll(s, -a) * np.roll(c, -sector)
    out[1::2] = np.roll(s, -b) * np.roll(c, -sector - 3) * np.roll(z, -(a % 8))
    return out


def lte(rng: np.random.Generator, seconds: float) -> IQ:
    """The downlink of a 5 MHz carrier: 25 resource blocks, normal prefix, frequency division."""
    group, sector = int(rng.integers(0, 168)), int(rng.integers(0, 3))
    cell = 3 * group + sector
    count = round(seconds * LTE_HZ)
    slots = (count // 76800 + 2) * 20
    width = _LTE_BLOCKS * 12
    cells = _load(rng, slots, 7, _LTE_BLOCKS, float(rng.uniform(0.3, 1.0)))
    index = np.arange(slots) % 20
    m = np.arange(2 * _LTE_BLOCKS)
    for slot in range(20):
        for symbol in (0, 4):
            seed = 1024 * (7 * (slot + 1) + symbol + 1) * (2 * cell + 1) + 2 * cell + 1
            values = _qpsk(_gold(seed, 440))[m + 110 - _LTE_BLOCKS]
            for port_shift in (0, 3):
                rows = np.flatnonzero(index == slot)
                cells[np.ix_(rows, [symbol], 6 * m + (port_shift + cell) % 6)] = values
    middle = np.arange(width // 2 - 31, width // 2 + 31)
    around = np.arange(width // 2 - 36, width // 2 + 36)
    for slot in (0, 10):
        rows = np.flatnonzero(index == slot)
        cells[np.ix_(rows, [5, 6], around)] = 0
        cells[np.ix_(rows, [5], middle)] = _lte_secondary(group, sector, slot == 10)
        cells[np.ix_(rows, [6], middle)] = _lte_primary(sector)
    numbers = np.concatenate([np.arange(-width // 2, 0), np.arange(1, width // 2 + 1)])
    iq = _modulate(cells, numbers, 512, 512)
    start = int(rng.integers(0, 76800))
    return unit(iq[start : start + count])


NR_HZ = 7_680_000


def _nr_primary(sector: int) -> NDArray:
    x = _shift_register((0, 4), (0, 1, 1, 0, 1, 1, 1), 127)
    return 1 - 2 * x[(np.arange(127) + 43 * sector) % 127]


def _nr_secondary(group: int, sector: int) -> NDArray:
    start = (1, 0, 0, 0, 0, 0, 0)
    x0, x1 = _shift_register((0, 4), start, 127), _shift_register((0, 1), start, 127)
    n = np.arange(127)
    m0, m1 = 15 * (group // 112) + 5 * sector, group % 112
    return (1 - 2 * x0[(n + m0) % 127]) * (1 - 2 * x1[(n + m1) % 127])


def nr(rng: np.random.Generator, seconds: float, spacing_hz: int = 15_000) -> IQ:
    """The downlink of a 5 MHz carrier at 15 kHz spacing, or of 24 blocks (8.6 MHz) at 30 kHz."""
    double = spacing_hz // 15_000
    rate = NR_HZ * double
    blocks, first = (25, 2) if double == 1 else (24, 4)  # case A and case B of TS 38.213
    group, sector = int(rng.integers(0, 336)), int(rng.integers(0, 3))
    cell = 3 * group + sector
    count = round(seconds * rate)
    # rows of half a millisecond, which hold 7 or 14 symbols and start with a longer prefix
    rows = (count // (rate // 50) + 2) * 40
    symbols = 7 * double
    width = blocks * 12
    cells = _load(rng, rows, symbols, blocks, float(rng.uniform(0.2, 0.9)))
    left = width // 2 - 120
    pilots = np.arange(cell % 4, 240, 4)
    seed = 2048 * (cell // 4 + 1) + 64 + cell % 4
    reference = _qpsk(_gold(seed, 288))
    every = np.arange(rows) % 40 == 0
    beams = np.flatnonzero(every)
    for offset in range(4):
        at = first + offset
        here = beams + at // symbols
        block = np.zeros((here.size, 240), np.complex64)
        if offset == 0:
            block[:, 56:183] = _nr_primary(sector)
        else:
            block[:] = _qpsk(random_bits(rng, 480 * here.size)).reshape(here.size, 240)
            if offset == 2:
                block[:, pilots[pilots < 48]] = reference[60:72]
                block[:, pilots[pilots >= 192]] = reference[72:84]
                block[:, 48:192] = 0
                block[:, 56:183] = _nr_secondary(group, sector)
            else:
                block[:, pilots] = reference[:60] if offset == 1 else reference[84:]
        cells[here, at % symbols] = 0
        cells[here, at % symbols, left : left + 240] = block
    iq = _modulate(cells, np.arange(width) - width // 2, 512, 512 * double)
    start = int(rng.integers(0, rate // 50))
    return unit(iq[start : start + count])


GENERATORS = (
    Generator("gsm", GSM_HZ, 240_000, (925_200_000, 959_800_000), gsm),
    Generator("gsm-r", GSM_HZ, 240_000, (918_400_000, 924_800_000), gsm),
    Generator("lte", LTE_HZ, 4_500_000, (791_000_000, 821_000_000), lte),
    Generator("nr", NR_HZ, 4_500_000, (758_000_000, 788_000_000), nr),
)
