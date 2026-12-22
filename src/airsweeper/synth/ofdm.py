"""DAB, DVB-T, DVB-T2 and a made-up OFDM system.

Standards: ETSI EN 300 401 V2.1.1 (DAB, transmission mode I), ETSI EN 300 744 V1.6.2 (DVB-T) and
ETSI EN 302 755 V1.4.1 (DVB-T2).

What is real and what is random. After scrambling and coding, programme data looks like random bits,
so the audio and video cells are random points of the constellation. Everything a receiver uses to
find and lock to the signal follows the standard:

* DAB: null symbol, phase reference symbol, differential QPSK, frequency interleaving, and a Fast
  Information Channel with checksums, energy dispersal and convolutional coding.
* DVB-T: scattered and continual pilots, and TPS carriers with their BCH code.
* DVB-T2: the P1 symbol, P2 pilots, scattered and edge pilots. Continual pilots and the layer 1
  signalling are left out: their cells hold random data.
"""

from __future__ import annotations

from functools import cache

import numpy as np
from numpy.typing import NDArray
from scipy import fft

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, random_bits, unit

ELEMENT_HZ = 64e6 / 7  # one over the elementary period of an 8 MHz television channel


def _symbols(cells: NDArray, size: int, first: int) -> NDArray[np.complex64]:
    """Inverse transform of rows of cells; first is the carrier number of column 0, 0 being the
    centre."""
    grid = np.zeros((cells.shape[0], size), np.complex64)
    grid[:, (first + np.arange(cells.shape[1])) % size] = cells
    return fft.ifft(grid, axis=1, overwrite_x=True) * np.float32(np.sqrt(size))


def _prefixed(body: NDArray[np.complex64], guard: int) -> NDArray[np.complex64]:
    return np.concatenate([body[:, body.shape[1] - guard :], body], axis=1)


def _qam(rng: np.random.Generator, shape: tuple[int, ...], side: int) -> NDArray[np.complex64]:
    """Random points of a square constellation with side by side points, mean power 1."""
    levels = (2 * np.arange(side) - side + 1) / np.sqrt(2 * (side**2 - 1) / 3)
    levels = levels.astype(np.float32)
    points = np.empty(shape, np.complex64)
    points.real = levels[rng.integers(0, side, shape)]
    points.imag = levels[rng.integers(0, side, shape)]
    return points


def _cut(iq: NDArray[np.complex64], rng: np.random.Generator, spare: int, count: int) -> IQ:
    """A stretch that starts at a random moment, as a recording does."""
    start = int(rng.integers(0, spare))
    return unit(iq[start : start + count])


# DAB ---------------------------------------------------------------------------------------------

DAB_HZ = 2_048_000
_NULL, _GUARD, _USEFUL, _CARRIERS = 2656, 504, 2048, 1536
# Table 23: i and n for each block of 32 carriers, from -768 up and from 1 up
_PRS_I = (0, 1, 2, 3) * 6 + (0, 3, 2, 1) * 6
_PRS_N = (
    *(1, 2, 0, 1, 3, 2, 2, 3, 2, 1, 2, 3, 1, 2, 3, 3, 2, 2, 2, 1, 1, 3, 1, 2),
    *(3, 1, 1, 1, 2, 2, 1, 0, 2, 2, 3, 3, 0, 2, 1, 3, 3, 3, 3, 0, 3, 0, 1, 1),
)
# Table 24: h for j = 0 to 15; it repeats for 16 to 31
_PRS_H = (
    (0, 2, 0, 0, 0, 0, 1, 1, 2, 0, 0, 0, 2, 2, 1, 1),
    (0, 3, 2, 3, 0, 1, 3, 0, 2, 1, 2, 3, 2, 3, 3, 0),
    (0, 0, 0, 2, 0, 2, 1, 3, 2, 2, 0, 2, 2, 0, 1, 3),
    (0, 1, 2, 1, 0, 3, 3, 2, 2, 3, 2, 1, 2, 1, 3, 2),
)
LABEL = "TEST1"
ENSEMBLE = 0xF0F1


def _phase_reference() -> NDArray[np.complex64]:
    """Carriers -768 to 768, the centre one empty."""
    quarter = [
        _PRS_H[i][j % 16] + n for i, n in zip(_PRS_I, _PRS_N, strict=True) for j in range(32)
    ]
    values = np.exp(0.5j * np.pi * np.array(quarter))
    return np.insert(values, _CARRIERS // 2, 0).astype(np.complex64)


def _interleaver() -> NDArray[np.int64]:
    """Column of carrier F(n) in a row that runs from -768 to 768."""
    out, value = [], 0
    for _ in range(2048):
        if 256 <= value <= 1792 and value != 1024:
            out.append(value - 1024 + 768)
        value = (13 * value + 511) % 2048
    return np.array(out)


def _dispersal(count: int) -> Bits:
    register = [1] * 9
    out = np.empty(count, np.uint8)
    for i in range(count):
        out[i] = register[4] ^ register[8]
        register = [int(out[i]), *register[:8]]
    return out


def _fib(groups: list[int]) -> Bits:
    """A Fast Information Block: 30 bytes and their checksum."""
    data = [*groups, 0xFF] if len(groups) < 30 else groups
    data = data + [0] * (30 - len(data))
    bits = np.unpackbits(np.array(data, np.uint8))
    return np.concatenate([bits, bits_of(crc(bits, 0x1021, 16, 0xFFFF) ^ 0xFFFF, 16)])


def _fic_codeword(cif: int, dispersal: Bits) -> Bits:
    """Three blocks for one common interleaved frame, scrambled and coded to 2,304 bits."""
    name = LABEL.ljust(16).encode("ascii")
    identity = [ENSEMBLE >> 8, ENSEMBLE & 0xFF]
    count = [cif // 250 % 20, cif % 250]
    first = _fib([0x05, 0x00, *identity, *count, 0x35, 0x00, *identity, *name, 0xF8, 0x00])
    bits = np.concatenate([first, _fib([]), _fib([])]) ^ dispersal
    padded = np.concatenate([np.zeros(6, np.uint8), bits, np.zeros(6, np.uint8)])

    def tap(*delays: int) -> Bits:
        return np.bitwise_xor.reduce([padded[6 - d : padded.size - d] for d in delays])

    one, two, three = tap(0, 2, 3, 5, 6), tap(0, 1, 2, 3, 6), tap(0, 1, 4, 6)
    mother = np.stack([one, two, three, one], axis=1).ravel()
    keep16 = np.tile([1, 1, 1, 0], 8)
    keep15 = np.concatenate([np.tile([1, 1, 1, 0], 7), [1, 1, 0, 0]])
    keep = np.concatenate([np.tile(keep16, 21 * 4), np.tile(keep15, 3 * 4), [1, 1, 0, 0] * 6])
    return mother[keep.astype(bool)]


def dab(rng: np.random.Generator, seconds: float) -> IQ:
    count = round(seconds * DAB_HZ)
    length = _NULL + 76 * (_GUARD + _USEFUL)
    frames = count // length + 2
    reference, where, dispersal = _phase_reference(), _interleaver(), _dispersal(768)
    counter = int(rng.integers(0, 1250)) * 4
    out = np.zeros((frames, length), np.complex64)
    for frame in range(frames):
        fic = [_fic_codeword((counter + 4 * frame + i) % 5000, dispersal) for i in range(4)]
        coded = np.concatenate([*fic, random_bits(rng, 72 * 2 * _CARRIERS)])
        pairs = 1.0 - 2.0 * coded.reshape(75, 2, _CARRIERS)
        steps = np.ones((76, _CARRIERS + 1), np.complex64)
        steps[0] = reference
        steps[1:, where] = (pairs[:, 0] + 1j * pairs[:, 1]) / np.sqrt(2)
        cells = np.cumprod(steps, axis=0)
        out[frame, _NULL:] = _prefixed(_symbols(cells, _USEFUL, -768), _GUARD).ravel()
    return _cut(out.ravel(), rng, length, count)


# DVB-T -------------------------------------------------------------------------------------------

# Table 7: the continual pilots of the 8K mode; those up to 1704 are the 2K mode's
_CONTINUAL = (
    *(0, 48, 54, 87, 141, 156, 192, 201, 255, 279, 282, 333, 432, 450, 483, 525, 531, 618, 636),
    *(714, 759, 765, 780, 804, 873, 888, 918, 939, 942, 969, 984, 1050, 1101, 1107, 1110, 1137),
    *(1140, 1146, 1206, 1269, 1323, 1377, 1491, 1683, 1704, 1752, 1758, 1791, 1845, 1860, 1896),
    *(1905, 1959, 1983, 1986, 2037, 2136, 2154, 2187, 2229, 2235, 2322, 2340, 2418, 2463, 2469),
    *(2484, 2508, 2577, 2592, 2622, 2643, 2646, 2673, 2688, 2754, 2805, 2811, 2814, 2841, 2844),
    *(2850, 2910, 2973, 3027, 3081, 3195, 3387, 3408, 3456, 3462, 3495, 3549, 3564, 3600, 3609),
    *(3663, 3687, 3690, 3741, 3840, 3858, 3891, 3933, 3939, 4026, 4044, 4122, 4167, 4173, 4188),
    *(4212, 4281, 4296, 4326, 4347, 4350, 4377, 4392, 4458, 4509, 4515, 4518, 4545, 4548, 4554),
    *(4614, 4677, 4731, 4785, 4899, 5091, 5112, 5160, 5166, 5199, 5253, 5268, 5304, 5313, 5367),
    *(5391, 5394, 5445, 5544, 5562, 5595, 5637, 5643, 5730, 5748, 5826, 5871, 5877, 5892, 5916),
    *(5985, 6000, 6030, 6051, 6054, 6081, 6096, 6162, 6213, 6219, 6222, 6249, 6252, 6258, 6318),
    *(6381, 6435, 6489, 6603, 6795, 6816),
)
# Table 8: the TPS carriers; those up to 1687 are the 2K mode's
_TPS = (
    *(34, 50, 209, 346, 413, 569, 595, 688, 790, 901, 1073, 1219, 1262, 1286, 1469, 1594, 1687),
    *(1738, 1754, 1913, 2050, 2117, 2273, 2299, 2392, 2494, 2605, 2777, 2923, 2966, 2990, 3173),
    *(3298, 3391, 3442, 3458, 3617, 3754, 3821, 3977, 4003, 4096, 4198, 4309, 4481, 4627, 4670),
    *(4694, 4877, 5002, 5095, 5146, 5162, 5321, 5458, 5525, 5681, 5707, 5800, 5902, 6013, 6185),
    *(6331, 6374, 6398, 6581, 6706, 6799),
)
_DVBT_GUARDS = (32, 16, 8, 4)  # in the order of table 14


@cache
def _pilot_bits(count: int) -> Bits:
    """Reference sequence X^11 + X^2 + 1, started with ones."""
    out = np.ones(count, np.uint8)
    for i in range(11, count):
        out[i] = out[i - 11] ^ out[i - 9]
    return out


def _tps_block(frame: int, guard: int, is_8k: bool) -> Bits:
    sync = 0b0011010111101110 if frame % 2 == 0 else 0b1100101000010001
    fields = ((sync, 16), (0b010111, 6), (frame, 2), (0b10, 2), (0, 3), (0b001, 3), (0, 3))
    tail = ((_DVBT_GUARDS.index(guard), 2), (int(is_8k), 2), (0, 8), (0, 6))
    bits = np.concatenate([bits_of(value, size) for value, size in (*fields, *tail)])
    return np.concatenate([[0], bits, bits_of(crc(bits, 0x377, 14), 14)]).astype(np.uint8)


def dvb_t(
    rng: np.random.Generator, seconds: float, guard: int | None = None, is_8k: bool | None = None
) -> IQ:
    """guard is the useful part over the guard interval. The mode is picked at random if not
    given."""
    guard = guard or int(rng.choice(_DVBT_GUARDS))
    is_8k = bool(rng.random() < 0.7) if is_8k is None else is_8k
    size, last = (8192, 6816) if is_8k else (2048, 1704)
    count = round(seconds * ELEMENT_HZ)
    length = size + size // guard
    rows = count // length + 2
    symbol = int(rng.integers(0, 272)) + np.arange(rows)
    cells = _qam(rng, (rows, last + 1), 8)
    signs = 1.0 - 2.0 * _pilot_bits(last + 1)
    blocks = np.concatenate([_tps_block(frame, guard, is_8k) for frame in range(4)])
    turns = np.cumsum(blocks.reshape(4, 68), axis=1).ravel()[symbol % 272] % 2
    signalling = np.array([k for k in _TPS if k <= last])
    cells[:, signalling] = (1.0 - 2.0 * turns)[:, None] * signs[signalling]
    pilots = np.array([k for k in _CONTINUAL if k <= last])
    cells[:, pilots] = 4 / 3 * signs[pilots]
    for phase in range(4):
        scattered = np.arange(3 * phase, last + 1, 12)
        cells[np.ix_(symbol % 4 == phase, scattered)] = 4 / 3 * signs[scattered]
    body = _symbols(cells, size, -(last // 2))
    return _cut(_prefixed(body, size // guard).ravel(), rng, length, count)


# DVB-T2 ------------------------------------------------------------------------------------------

# Table 68: the active carriers of P1
_P1_CARRIERS = (
    *(44, 45, 47, 51, 54, 59, 62, 64, 65, 66, 70, 75, 78, 80, 81, 82, 84, 85, 87, 88, 89, 90),
    *(94, 96, 97, 98, 102, 107, 110, 112, 113, 114, 116, 117, 119, 120, 121, 122, 124, 125, 127),
    *(131, 132, 133, 135, 136, 137, 138, 142, 144, 145, 146, 148, 149, 151, 152, 153, 154, 158),
    *(160, 161, 162, 166, 171, 172, 173, 175, 179, 182, 187, 190, 192, 193, 194, 198, 203, 206),
    *(208, 209, 210, 212, 213, 215, 216, 217, 218, 222, 224, 225, 226, 230, 235, 238, 240, 241),
    *(242, 244, 245, 247, 248, 249, 250, 252, 253, 255, 259, 260, 261, 263, 264, 265, 266, 270),
    *(272, 273, 274, 276, 277, 279, 280, 281, 282, 286, 288, 289, 290, 294, 299, 300, 301, 303),
    *(307, 310, 315, 318, 320, 321, 322, 326, 331, 334, 336, 337, 338, 340, 341, 343, 344, 345),
    *(346, 350, 352, 353, 354, 358, 363, 364, 365, 367, 371, 374, 379, 382, 384, 385, 386, 390),
    *(395, 396, 397, 399, 403, 406, 411, 412, 413, 415, 419, 420, 421, 423, 424, 425, 426, 428),
    *(429, 431, 435, 438, 443, 446, 448, 449, 450, 454, 459, 462, 464, 465, 466, 468, 469, 471),
    *(472, 473, 474, 478, 480, 481, 482, 486, 491, 494, 496, 497, 498, 500, 501, 503, 504, 505),
    *(506, 508, 509, 511, 515, 516, 517, 519, 520, 521, 522, 526, 528, 529, 530, 532, 533, 535),
    *(536, 537, 538, 542, 544, 545, 546, 550, 555, 558, 560, 561, 562, 564, 565, 567, 568, 569),
    *(570, 572, 573, 575, 579, 580, 581, 583, 584, 585, 586, 588, 589, 591, 595, 598, 603, 604),
    *(605, 607, 611, 612, 613, 615, 616, 617, 618, 622, 624, 625, 626, 628, 629, 631, 632, 633),
    *(634, 636, 637, 639, 643, 644, 645, 647, 648, 649, 650, 654, 656, 657, 658, 660, 661, 663),
    *(664, 665, 666, 670, 672, 673, 674, 678, 683, 684, 689, 692, 696, 698, 699, 701, 702, 703),
    *(704, 706, 707, 708, 712, 714, 715, 717, 718, 719, 720, 722, 723, 725, 726, 727, 729, 733),
    *(734, 735, 736, 738, 739, 740, 744, 746, 747, 748, 753, 756, 760, 762, 763, 765, 766, 767),
    *(768, 770, 771, 772, 776, 778, 779, 780, 785, 788, 792, 794, 795, 796, 801, 805, 806, 807),
    809,
)
# Table 69: S1 = 000 is DVB-T2 with one transmitter
_S1 = "124721741D482E7B"
_S2 = {  # by transform size, for guard intervals that DVB-T does not have
    32768: "2EDE7B8B1DED48B821D1748412E247B72E217B741D124847212E747B121D4748",  # 1110
    16384: "12E247B721D174841DED48B82EDE7B8B121D4748212E747B1D1248472E217B74",  # 1000
}
_FRAME_SIGNS = "4DC2AF7BD8C3C9A1E76C9A090AF1C311"  # table 56, the first 128 of 2,624


def _hex_bits(text: str) -> Bits:
    return np.unpackbits(np.frombuffer(bytes.fromhex(text), np.uint8))


def _p1(size: int) -> NDArray[np.complex64]:
    """The 2,048 samples that open a frame: a symbol between two frequency-shifted copies of its
    ends."""
    pattern = np.concatenate([_hex_bits(part) for part in (_S1, _S2[size], _S1)])
    register = [int(c) for c in "100111001000110"]
    scramble = np.empty(384, np.uint8)
    for i in range(384):
        scramble[i] = register[13] ^ register[14]
        register = [int(scramble[i]), *register[:14]]
    values = (1.0 - 2.0 * (np.cumsum(pattern) % 2)) * (1.0 - 2.0 * scramble)
    row = np.zeros((1, 853), np.complex64)
    row[0, np.array(_P1_CARRIERS)] = values * np.sqrt(1024 / 384)
    main = _symbols(row, 1024, -426)[0]
    shift = np.exp(2j * np.pi * np.arange(1024) / 1024)
    return np.concatenate([(main * shift)[:542], main, (main * shift)[542:]]).astype(np.complex64)


def dvb_t2(rng: np.random.Generator, seconds: float, size: int | None = None) -> IQ:
    """Extended carriers, guard interval 1/128, pilot pattern PP7: 32K as used in the UK, or 16K."""
    size = size or int(rng.choice([32768, 16384]))
    last, extra, rows, p2_step, p2_level = (
        (27840, 288, 60, 6, np.sqrt(37) / 5)
        if size == 32768
        else (13920, 144, 120, 3, np.sqrt(31) / 5)
    )
    count = round(seconds * ELEMENT_HZ)
    guard = size // 128
    length = 2048 + rows * (size + guard)
    frames = count // length + 2
    start = int(rng.integers(0, length))
    level = 7 / 3
    signs = 1.0 - 2.0 * _pilot_bits(last + 1)
    flips = 1.0 - 2.0 * _hex_bits(_FRAME_SIGNS)[:rows]
    k = np.arange(last + 1)
    ends = (k < extra) | (k > last - extra)
    p1 = _p1(size)
    out = np.empty(count, np.complex64)
    for frame in range(frames):
        begin = frame * length - start
        if begin >= count:
            break
        cells = _qam(rng, (rows, last + 1), 16)
        for symbol in range(rows):
            if symbol == 0:
                at, height = np.flatnonzero((k % p2_step == 0) | ends), p2_level
            else:
                at = np.arange((extra + 24 * (symbol % 4)) % 96, last + 1, 96)
                at, height = np.union1d(at, [0, last]), level
            cells[symbol, at] = height * signs[at] * flips[symbol]
        cells *= np.float32(np.sqrt(size / (last + 1)))
        body = _prefixed(_symbols(cells, size, -(last // 2)), guard).ravel()
        whole = np.concatenate([p1 / np.sqrt(np.mean(np.abs(p1) ** 2)), body])
        a, b = max(0, -begin), min(length, count - begin)
        out[begin + a : begin + b] = whole[a:b]
    return unit(out)


# A system that is in no list ---------------------------------------------------------------------

PLAIN_HZ = 2_048_000


def plain_ofdm(rng: np.random.Generator, seconds: float) -> IQ:
    """QPSK on carriers across 1 MHz, with a spacing and guard interval that no listed system
    uses."""
    size = int(rng.choice([256, 512, 1024]))
    guard = size // int(rng.choice([4, 8, 16]))
    carriers = size * 1_000_000 // PLAIN_HZ
    count = round(seconds * PLAIN_HZ)
    rows = count // (size + guard) + 2
    body = _symbols(_qam(rng, (rows, carriers), 2), size, -(carriers // 2))
    return _cut(_prefixed(body, guard).ravel(), rng, size + guard, count)


GENERATORS = (
    Generator(
        "dab",
        DAB_HZ,
        1_536_000,
        (175_000_000, 239_000_000),
        dab,
        markers=(LABEL, str(ENSEMBLE), f"{ENSEMBLE:X}"),
    ),
    Generator("dvb-t", ELEMENT_HZ, 7_610_000, (474_000_000, 690_000_000), dvb_t),
    Generator("dvb-t2", ELEMENT_HZ, 7_770_000, (474_000_000, 690_000_000), dvb_t2),
    Generator("ofdm", PLAIN_HZ, 1_000_000, (400_000_000, 1_000_000_000), plain_ofdm),
)
