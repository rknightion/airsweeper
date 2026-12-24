"""Digital voice generators: DMR, dPMR, NXDN, P25 phases 1 and 2, YSF, D-STAR and M17.

Standards: ETSI TS 102 361-1 V2.5.1 and 102 361-2 (DMR), ETSI TS 102 658 V2.6.1 (dPMR), NXDN TS 1-A
version 1.3, TIA-102.BAAA-A (P25 phase 1), JARL D-STAR technical requirements, Yaesu Amateur Radio
Digital Specifications 1.02 (YSF) and the M17 specification 2.2. TIA-102.BBAC is not public: the
phase 2 slot order and ISCH words were read from op25, and its pulse shape from a Viavi application
note.

Speech is random bits, as a vocoder's output looks. Framing, sync words and header checksums are real.
These parts are random instead of coded: CACH payload (DMR), CCH (dPMR), SACCH (NXDN), slow data
(D-STAR), DCH (YSF) and the bursts of P25 phase 2.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np
from numpy.typing import NDArray

from airsweeper.synth.base import (
    IQ,
    Bits,
    Generator,
    bits_of,
    crc,
    dibits_to_levels,
    fm,
    gfsk,
    random_bits,
    rrc_taps,
    shape,
    unit,
)

RATE = 48_000

# ---------------------------------------------------------------- codes


def hex_bits(text: str) -> Bits:
    return bits_of(int(text, 16), 4 * len(text))


def to_int(bits: Bits) -> int:
    return int("".join(map(str, bits.tolist())) or "0", 2)


def cyclic(value: int, data_bits: int, check_bits: int, polynomial: int) -> int:
    """Remainder of value times x to the check_bits, divided by the polynomial."""
    rest = value << check_bits
    for bit in range(data_bits + check_bits - 1, check_bits - 1, -1):
        if rest >> bit & 1:
            rest ^= polynomial << (bit - check_bits)
    return rest


def golay24(value: int) -> int:
    """Extended Golay (24,12). With a value below 256 it is also DMR's (20,8) code."""
    word = value << 11 | cyclic(value, 12, 11, 0xC75)
    return word << 1 | word.bit_count() & 1


def by_rows(data: Bits, rows: Sequence[int], width: int) -> Bits:
    """Data followed by its check bits; rows holds the check bits that each data bit turns over."""
    checks = 0
    for bit, row in zip(data.tolist(), rows, strict=True):
        checks ^= row * bit
    return np.concatenate([data, bits_of(checks, width)])


HAMMING_15_11 = (9, 13, 15, 14, 7, 10, 5, 11, 12, 6, 3)
HAMMING_13_9 = (15, 14, 7, 10, 5, 11, 12, 6, 3)
HAMMING_16_11 = (19, 26, 31, 28, 14, 21, 11, 22, 25, 13, 7)
HAMMING_10_6 = (14, 13, 11, 7, 3, 12)
RESIDUE_16_7 = (0x04F, 0x11E, 0x1B7, 0x1E2, 0x1C9, 0x0E5, 0x073)


def reed_solomon(data: Sequence[int], checks: int, bits: int, field: int) -> list[int]:
    """Systematic code whose generator has the roots a^1 to a^checks."""
    size = (1 << bits) - 1
    powers = [1]
    for _ in range(size - 1):
        following = powers[-1] << 1
        powers.append(following ^ field if following >> bits else following)
    logs = {value: index for index, value in enumerate(powers)}

    def times(a: int, b: int) -> int:
        return powers[(logs[a] + logs[b]) % size] if a and b else 0

    generator = [1]
    for root in range(1, checks + 1):
        longer = [*generator, 0]
        for index, value in enumerate(generator):
            longer[index + 1] ^= times(value, powers[root])
        generator = longer
    rest = [*data, *[0] * checks]
    for index in range(len(data)):
        lead = rest[index]
        for offset, value in enumerate(generator):
            rest[index + offset] ^= times(lead, value)
    return [*data, *rest[len(data) :]]


def convolve(bits: Bits, taps: Sequence[Sequence[int]]) -> Bits:
    """Rate 1/2 code; each entry of taps lists the delays that make one output bit."""
    outputs = []
    for delays in taps:
        out = np.zeros(bits.size, np.uint8)
        for delay in delays:
            out[delay:] ^= bits[: bits.size - delay]
        outputs.append(out)
    return np.stack(outputs, axis=1).ravel()


K5 = ((0, 3, 4), (0, 1, 2, 4))
K3 = ((0, 1, 2), (0, 2))


# ---------------------------------------------------------------- pulse shapes


def spectrum_taps(
    response: Callable[[NDArray[np.float64]], NDArray[np.float64]], sps: int, symbol_rate: float
) -> NDArray[np.float64]:
    """Taps of a filter given by its frequency response, for impulses once a symbol."""
    count = 16 * sps
    freqs = np.abs(np.fft.fftfreq(count, 1.0 / (sps * symbol_rate)))
    taps = np.fft.fftshift(np.fft.ifft(response(freqs)).real) * sps
    return np.append(taps, taps[0]) * np.hanning(count + 3)[1:-1] ** 0.2


def _roll(f: NDArray[np.float64], symbol_rate: float, alpha: float) -> NDArray[np.float64]:
    """Raised cosine response."""
    x = (f / symbol_rate - (1 - alpha) / 2) / alpha
    return 0.5 + 0.5 * np.cos(np.pi * np.clip(x, 0, 1))


def rrc_sinc(symbol_rate: float) -> Callable[[NDArray[np.float64]], NDArray[np.float64]]:
    """NXDN and dPMR: root raised cosine times the spectrum of a rectangular symbol."""
    return lambda f: np.sqrt(_roll(f, symbol_rate, 0.2)) * np.sinc(f / symbol_rate)


def c4fm_shape(f: NDArray[np.float64]) -> NDArray[np.float64]:
    """TIA-102.BAAA-A 9.3 and 9.4: raised cosine divided by the spectrum of a rectangular symbol."""
    return _roll(f, 4800, 0.2) / np.sinc(np.minimum(f, 2880) / 4800)


def four_level(bits: Bits, sps: int, rate: float, inner_hz: float, taps: NDArray) -> IQ:
    return fm(shape(dibits_to_levels(bits), sps, taps) * inner_hz, rate)


def cut(rng: np.random.Generator, iq: IQ, seconds: float, rate: float, spare: int) -> IQ:
    """A stretch that starts anywhere in the first spare samples, as a recording does."""
    first = int(rng.integers(0, max(1, spare)))
    return iq[first : first + round(seconds * rate)]


# ---------------------------------------------------------------- DMR

BS_VOICE, BS_DATA = hex_bits("755FD7DF75F7"), hex_bits("DFF57D75DF5D")
MS_VOICE, MS_DATA = hex_bits("7F7D5DD57DFD"), hex_bits("D5D7F77FD757")
IDLE = hex_bits("FF83DF1732094ED1E7CD8A91")
LC_HEADER, TERMINATOR, CSBK, DATA_IDLE = 1, 2, 3, 9
TALKGROUP, SOURCE = 7654321, 1234567
COLOUR = 5


def bptc(info: Bits) -> Bits:
    """BPTC (196,96), interleaved."""
    rows = np.concatenate([np.zeros(3, np.uint8), info]).reshape(9, 11)
    coded = np.stack([by_rows(row, HAMMING_15_11, 4) for row in rows])
    whole = np.stack([by_rows(column, HAMMING_13_9, 4) for column in coded.T], axis=1)
    out = np.zeros(196, np.uint8)
    out[np.arange(1, 196) * 181 % 196] = whole.ravel()
    return out


def dmr_data(data_type: int, info: Bits, sync: Bits) -> Bits:
    slot = bits_of(golay24(COLOUR << 4 | data_type), 20)
    payload = bptc(info)
    return np.concatenate([payload[:98], slot[:10], sync, slot[10:], payload[98:]])


def csbk(opcode: int, body: Bits) -> Bits:
    """A final control block of the standard feature set, with its checksum."""
    head = np.concatenate([bits_of(0x80 | opcode, 8), bits_of(0, 8), body])
    return np.concatenate([head, bits_of(crc(head, 0x1021, 16) ^ 0xFFFF ^ 0xA5A5, 16)])


def link_control(options: int = 0) -> list[int]:
    """A group voice call; 0x40 in the service options marks it as private."""
    return [0, 0, options, *TALKGROUP.to_bytes(3), *SOURCE.to_bytes(3)]


def dmr_header(data_type: int, sync: Bits, options: int = 0) -> Bits:
    mask = 0x96 if data_type == LC_HEADER else 0x99
    words = reed_solomon(link_control(options), 3, 8, 0x11D)
    words[9:] = [value ^ mask for value in words[9:]]
    return dmr_data(data_type, np.concatenate([bits_of(w, 8) for w in words]), sync)


def embedded_control(options: int = 0) -> list[Bits]:
    """The link control spread over four voice bursts."""
    control = link_control(options)
    bits = np.concatenate([bits_of(value, 8) for value in control])
    total = bits_of(sum(control) % 31, 5)
    rows, at = [], 0
    for row in range(7):
        take = 11 if row < 2 else 10
        part = bits[at : at + take]
        at += take
        if row >= 2:
            part = np.append(part, total[row - 2])
        rows.append(by_rows(part, HAMMING_16_11, 5))
    rows.append(np.bitwise_xor.reduce(np.stack(rows), axis=0))
    return list(np.stack(rows).T.reshape(4, 32))


def dmr_superframe(rng: np.random.Generator, sync: Bits, options: int = 0) -> list[Bits]:
    """Six voice bursts: one with sync, five with embedded signalling."""
    middles = [sync]
    embedded = [*embedded_control(options), np.zeros(32, np.uint8)]
    for part, position in zip(embedded, (1, 3, 3, 2, 0), strict=True):
        emb = by_rows(bits_of(COLOUR << 3 | position, 7), RESIDUE_16_7, 9)
        middles.append(np.concatenate([emb[:8], part, emb[8:]]))
    return [
        np.concatenate([random_bits(rng, 108), middle, random_bits(rng, 108)]) for middle in middles
    ]


def dmr_downlink(rng: np.random.Generator, first: list[Bits], second: list[Bits]) -> Bits:
    """Both slots of a base station, each burst after its 24 bits of common channel."""
    out = []
    for index in range(2 * len(first)):
        tact = by_rows(np.array([1, index & 1, 0, 0], np.uint8), (5, 7, 6, 3), 3)
        cach = random_bits(rng, 24)
        cach[[0, 4, 8, 12, 14, 18, 22]] = tact
        out += [cach, (second if index & 1 else first)[index // 2]]
    return np.concatenate(out)


def dmr_iq(bits: Bits) -> IQ:
    return four_level(bits, 10, RATE, 648.0, rrc_taps(10, 0.2, 12))


def dmr_beacon(rng: np.random.Generator, seconds: float, *, errors: int = 0) -> IQ:
    """One 30 ms base station slot with random payload and no checkable data."""
    slot = random_bits(rng, 288)
    slot[120:168] = BS_DATA
    slot[120 : 120 + 2 * errors : 2] ^= 1
    out = np.zeros(round(seconds * RATE), np.complex64)
    start = max(0, out.size // 2 - 720)
    out[start : start + 1440] = dmr_iq(slot)[: out.size]
    return out


def make_dmr_base(rng: np.random.Generator, seconds: float, options: int = 0) -> IQ:
    """A repeater with a call in one slot and the other slot idle."""
    frames = int(seconds / 0.06) + 8
    call = [dmr_header(LC_HEADER, BS_DATA, options)]
    while len(call) < frames:
        call += dmr_superframe(rng, BS_VOICE, options)
    idle = [dmr_data(DATA_IDLE, IDLE, BS_DATA)] * frames
    return cut(rng, dmr_iq(dmr_downlink(rng, call[:frames], idle)), seconds, RATE, 2880)


def make_dmr_mobile(rng: np.random.Generator, seconds: float) -> IQ:
    """A handheld talking to a repeater: 27.5 ms on air in every 60 ms."""
    frames = int(seconds / 0.06) + 1
    call = [dmr_header(LC_HEADER, MS_DATA)]
    while len(call) < frames:
        call += dmr_superframe(rng, MS_VOICE)
    gap = random_bits(rng, 2 * 288 - 264)
    whole = dmr_iq(np.concatenate([part for burst in call for part in (gap, burst)]))
    t = (np.arange(whole.size) - gap.size // 2 * 10 + 5) % 2880
    # TS 102 361-1 clause 10.2.3 allows 1.5 ms for the power to rise and to fall
    gate = np.interp(t, [0, 1320, 1380, 2820, 2880], [1, 1, 0, 0, 1])
    return unit((whole * gate).astype(np.complex64))[: round(seconds * RATE)]


def make_dmr(rng: np.random.Generator, seconds: float) -> IQ:
    return (make_dmr_base if rng.random() < 0.5 else make_dmr_mobile)(rng, seconds)


# ---------------------------------------------------------------- dPMR and NXDN


def make_dpmr(rng: np.random.Generator, seconds: float) -> IQ:
    """Voice superframes: a sync word and a channel code take turns every 80 ms."""
    starts = [hex_bits("5FF77D"), hex_bits("577577")]
    parts = []
    for index in range(int(seconds / 0.08) + 3):
        parts += [starts[index % 2], random_bits(rng, 360)]
    taps = spectrum_taps(rrc_sinc(2400), 20, 2400)
    return cut(rng, four_level(np.concatenate(parts), 20, RATE, 350.0, taps), seconds, RATE, 7680)


def nxdn_bits(rng: np.random.Generator, frames: int) -> Bits:
    """A repeater's voice frames: sync word, link information, signalling and speech."""
    state, signs = [0, 0, 1, 0, 0, 1, 1, 1, 0], []  # S0 first
    for _ in range(182):
        signs.append(state[0])
        state = [*state[1:], state[0] ^ state[4]]
    turn = np.zeros(364, np.uint8)
    turn[::2] = signs  # turning over the first bit of a dibit changes the sign of its symbol
    link = np.array([1, 0, 1, 0, 1, 1, 1], np.uint8)
    link = np.append(link, link[:4].sum() % 2)
    spread = np.ones(16, np.uint8)
    spread[::2] = link
    parts = []
    for _ in range(frames):
        parts += [hex_bits("CDF59"), np.concatenate([spread, random_bits(rng, 348)]) ^ turn]
    return np.concatenate(parts)


def make_nxdn(rng: np.random.Generator, seconds: float) -> IQ:
    """The narrow form, 2,400 symbols a second."""
    bits = nxdn_bits(rng, int(seconds / 0.08) + 2)
    taps = spectrum_taps(rrc_sinc(2400), 20, 2400)
    return cut(rng, four_level(bits, 20, RATE, 350.0, taps), seconds, RATE, 3840)


def make_nxdn_wide(rng: np.random.Generator, seconds: float) -> IQ:
    """The 12.5 kHz form, 4,800 symbols a second."""
    bits = nxdn_bits(rng, int(seconds / 0.04) + 2)
    taps = spectrum_taps(rrc_sinc(4800), 10, 4800)
    return cut(rng, four_level(bits, 10, RATE, 800.0, taps), seconds, RATE, 1920)


# ---------------------------------------------------------------- P25

P25_SYNC = hex_bits("5575F5FF77FF")
BCH_POLYNOMIAL = 0o6331141367235453
NETWORK = 0x293


def p25_unit(unit_id: int, body: Bits) -> Bits:
    """Sync, network identifier and body, with a status symbol after every 70 bits."""
    value = NETWORK << 4 | unit_id
    word = value << 47 | cyclic(value, 16, 47, BCH_POLYNOMIAL)
    word = word << 1 | word.bit_count() & 1
    bits = np.concatenate([P25_SYNC, bits_of(word, 64), body])
    bits = np.concatenate([bits, np.zeros(-bits.size % 70, np.uint8)]).reshape(-1, 70)
    status = np.tile(np.array([1, 0], np.uint8), (bits.shape[0], 1))
    return np.concatenate([bits, status], axis=1).ravel()


def p25_voice(rng: np.random.Generator, unit_id: int, data: Sequence[int], checks: int) -> Bits:
    """A logical link data unit: nine voice frames around 24 short Hamming words."""
    words = [
        by_rows(bits_of(value, 6), HAMMING_10_6, 4) for value in reed_solomon(data, checks, 6, 0x43)
    ]
    parts = [random_bits(rng, 144)]
    for group in range(6):
        parts += [random_bits(rng, 144), *words[4 * group : 4 * group + 4]]
    # all-zero low speed data is a valid word of its cyclic code
    parts += [random_bits(rng, 144), np.zeros(32, np.uint8), random_bits(rng, 144)]
    return p25_unit(unit_id, np.concatenate(parts))


def sixes(bits: Bits) -> list[int]:
    return [to_int(part) for part in bits.reshape(-1, 6)]


def p25_iq(bits: Bits) -> IQ:
    return four_level(bits, 10, RATE, 600.0, spectrum_taps(c4fm_shape, 10, 4800))


def make_p25_1(rng: np.random.Generator, seconds: float, algorithm: int = 0x80) -> IQ:
    """The middle of a call: LDU1 and LDU2 in turn, 180 ms each. Algorithm 0x80 means in clear."""
    control = sixes(np.concatenate([bits_of(TALKGROUP & 0xFFFF, 48), bits_of(SOURCE, 24)]))
    cipher = sixes(np.concatenate([np.zeros(72, np.uint8), bits_of(algorithm, 8), bits_of(0, 16)]))
    parts = []
    for _ in range(int(seconds / 0.36) + 2):
        parts += [p25_voice(rng, 5, control, 12), p25_voice(rng, 10, cipher, 8)]
    return cut(rng, p25_iq(np.concatenate(parts)), seconds, RATE, 17280)


ISCH_SYNC = hex_bits("575D57F7FF")
# op25 lists these words for channels 0 and 1 at the three places in a superframe
ISCH_PLACES = ("184229D461", "1442F705EF", "1146A44F13", "1D467A9E9D", "1A4A2E239E", "164AF0F210")


def make_p25_2(rng: np.random.Generator, seconds: float) -> IQ:
    """A base station: 6,000 symbols a second of H-DQPSK, twelve 30 ms slots a superframe."""
    places = iter(ISCH_PLACES * (int(seconds / 0.36) + 3))
    parts = []
    for index in range(12 * (int(seconds / 0.36) + 2)):
        start = ISCH_SYNC if index % 4 >= 2 else hex_bits(next(places))
        parts += [start, random_bits(rng, 320)]
    turns = np.cumsum(dibits_to_levels(np.concatenate(parts))) * np.pi / 4
    # a raised cosine of roll-off 1 and 3,600 Hz, not the 3,000 Hz that the symbol rate suggests
    taps = spectrum_taps(lambda f: 0.5 + 0.5 * np.cos(np.pi * np.minimum(f / 7200, 1)), 8, 6000)
    iq = unit(shape(np.exp(1j * turns), 8, taps))
    return cut(rng, iq, seconds, RATE, 17280)


# ---------------------------------------------------------------- YSF


def fich(
    frame: int, *, kind: int = 1, mode: int = 2, last: int = 7, block: int = 0, final: int = 0
) -> Bits:
    """Frame information: a direct call, wide deviation."""
    data = np.concatenate(
        [
            bits_of(value, size)
            for value, size in (
                (kind, 2), (2, 2), (0, 2), (block, 2), (final, 2), (frame % 8, 3), (last, 3), (0, 1),
                (0, 1), (0, 3), (0, 1), (mode, 2), (0, 1), (0, 7),
            )
        ]
    )  # fmt: skip
    data = np.concatenate([data, bits_of(crc(data, 0x1021, 16) ^ 0xFFFF, 16)])
    words = [bits_of(golay24(to_int(part)), 24) for part in data.reshape(4, 12)]
    coded = convolve(np.concatenate([*words, np.zeros(4, np.uint8)]), K5)
    return coded.reshape(20, 5, 2).transpose(1, 0, 2).ravel()


def make_ysf(rng: np.random.Generator, seconds: float) -> IQ:
    parts = []
    for index in range(int(seconds / 0.1) + 2):
        parts += [hex_bits("D471C9634D"), fich(index), random_bits(rng, 720)]
    iq = four_level(np.concatenate(parts), 10, RATE, 900.0, rrc_taps(10, 0.2, 12))
    return cut(rng, iq, seconds, RATE, 4800)


# ---------------------------------------------------------------- D-STAR


def dstar_scramble(bits: Bits) -> Bits:
    state, out = [1] * 7, []
    for _ in range(bits.size):
        value = state[6] ^ state[3]
        out.append(value)
        state = [value, *state[:6]]
    return bits ^ np.array(out, np.uint8)


def low_bit_first(data: bytes) -> Bits:
    return np.unpackbits(np.frombuffer(data, np.uint8), bitorder="little")


def dstar_header() -> Bits:
    """Flags, five call sign fields and checksum: 660 bits after coding."""
    text = b"DIRECT  DIRECT  CQCQCQ  TEST1   TST2"
    data = bytes(3) + text
    # the checksum takes the low bit of each byte first, so it is worked on turned-round bits
    value = crc(low_bit_first(data), 0x1021, 16, 0xFFFF) ^ 0xFFFF
    bits = np.concatenate([low_bit_first(data), bits_of(value, 16), np.zeros(2, np.uint8)])
    coded = convolve(bits, K3)
    return dstar_scramble(np.concatenate([coded[row::24] for row in range(24)]))


def dstar_bits(rng: np.random.Generator, frames: int) -> Bits:
    """One transmission: header, frames of speech and slow data, and the closing pattern."""
    sync = np.array([int(c) for c in "101010101011010001101000"], np.uint8)
    start = np.array([int(c) for c in "10" * 32 + "111011001010000"], np.uint8)
    end = np.array([int(c) for c in "10" * 16 + "0001001101011110"], np.uint8)
    parts = [start, dstar_header()]
    for index in range(frames):
        parts += [random_bits(rng, 72), random_bits(rng, 24) if index % 21 else sync]
    return np.concatenate([*parts, random_bits(rng, 72), end])


def one_over(iq: IQ, seconds: float, lead_s: float = 0.1) -> IQ:
    """A transmission that starts a little after the recording does."""
    out = np.zeros(round(seconds * RATE), np.complex64)
    first = round(lead_s * RATE)
    out[first : first + iq.size] = iq[: out.size - first]
    return out


def make_dstar(rng: np.random.Generator, seconds: float) -> IQ:
    frames = max(1, int((seconds - 0.45) / 0.02))
    return one_over(gfsk(dstar_bits(rng, frames), 10, RATE, 1200.0, 0.5), seconds)


def make_dstar_middle(rng: np.random.Generator, seconds: float) -> IQ:
    """A recording that starts after the header has gone by."""
    bits = dstar_bits(rng, int(seconds / 0.02) + 40)[1000:]
    return gfsk(bits, 10, RATE, 1200.0, 0.5)[: round(seconds * RATE)]


# ---------------------------------------------------------------- M17

M17_RANDOM = hex_bits(
    "D6B5E23082FF8462BA4E9690D898DD5D0CC85243911DF86E682F35DA14EACD76198DD580D133871357182D2978C3"
)


def base40(text: str) -> int:
    value = 0
    for char in reversed(text):
        value = value * 40 + " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-/.".index(char)
    return value


def m17_setup() -> Bits:
    """Link setup: a voice stream in clear."""
    data = np.concatenate(
        [
            bits_of(base40("TEST2"), 48),
            bits_of(base40("TEST1"), 48),
            bits_of(0b101, 16),
            np.zeros(112, np.uint8),
        ]
    )
    return np.concatenate([data, bits_of(crc(data, 0x5935, 16, 0xFFFF), 16)])


def m17_code(bits: Bits, keep: Sequence[int]) -> Bits:
    coded = convolve(np.concatenate([bits, np.zeros(4, np.uint8)]), K5)
    return coded[np.resize(np.array(keep, bool), coded.size)]


def m17_frame(sync: str, bits: Bits) -> Bits:
    x = np.arange(368)
    out = np.empty(368, np.uint8)
    out[(45 * x + 92 * x * x) % 368] = bits
    return np.concatenate([hex_bits(sync), out ^ M17_RANDOM])


def m17_bits(rng: np.random.Generator, frames: int, payload: bytes | None = None) -> Bits:
    setup = m17_setup()
    parts = [np.tile(hex_bits("77"), 48)]
    parts.append(m17_frame("55F7", m17_code(setup, [1, *[1, 0, 1, 1] * 15])))
    for index in range(frames):
        chunk = np.concatenate([setup.reshape(6, 40)[index % 6], bits_of(index % 6 << 5, 8)])
        link = [bits_of(golay24(to_int(part)), 24) for part in chunk.reshape(4, 12)]
        number = index % 0x8000 | (0x8000 if index == frames - 1 else 0)
        voice = (
            random_bits(rng, 128)
            if payload is None
            else np.unpackbits(np.frombuffer(payload, np.uint8, count=16, offset=16 * index))
        )
        stream = np.concatenate([bits_of(number, 16), voice])
        body = np.concatenate([*link, m17_code(stream, [1] * 11 + [0])])
        parts.append(m17_frame("FF5D", body))
    return np.concatenate([*parts, np.tile(hex_bits("555D"), 24)])


def make_m17(rng: np.random.Generator, seconds: float) -> IQ:
    frames = max(1, int((seconds - 0.25) / 0.04))
    bits = m17_bits(rng, frames)
    return one_over(four_level(bits, 10, RATE, 800.0, rrc_taps(10, 0.5, 12)), seconds)


UHF = (430_000_000, 460_000_000)
AMATEUR = (430_000_000, 440_000_000)

GENERATORS = (
    Generator("dmr", RATE, 7600, UHF, make_dmr, 2.0, (str(TALKGROUP), str(SOURCE))),
    Generator("dpmr", RATE, 4000, (446_100_000, 446_200_000), make_dpmr, 2.0),
    Generator("nxdn", RATE, 4000, UHF, make_nxdn, 2.0),
    Generator("p25-1", RATE, 8400, UHF, make_p25_1, 2.0, (str(SOURCE), str(TALKGROUP & 0xFFFF))),
    Generator("p25-2", RATE, 9800, (769_000_000, 775_000_000), make_p25_2, 2.0),
    Generator("ysf", RATE, 9500, AMATEUR, make_ysf, 1.5),
    Generator("dstar", RATE, 5000, AMATEUR, make_dstar, 2.0, ("TEST1", "TST2")),
    Generator("m17", RATE, 9000, AMATEUR, make_m17, 1.5, ("TEST1", "TEST2")),
)
