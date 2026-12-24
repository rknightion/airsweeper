"""Control channels of trunked radio: DMR tier III, P25, MPT 1327, EDACS and SmartNet.

DMR tier III follows ETSI TS 102 361-4 V1.11.1 and P25 follows TIA-102.BAAA-A. The message layouts of
P25 (TIA-102.AABC) are not public, so only opcode and checksum are real there and the rest is random.

MPT 1327 framing and check bits were read from the multimon-ng decoder. EDACS and SmartNet are
proprietary: their framing was read from the open decoders dsd-fme and op25, not from a standard.
"""

from __future__ import annotations

from functools import cache

import numpy as np

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, fm, gfsk, random_bits
from airsweeper.synth.fourfsk import (
    BS_DATA,
    CSBK,
    DATA_IDLE,
    IDLE,
    csbk,
    cut,
    cyclic,
    dmr_data,
    dmr_downlink,
    dmr_iq,
    p25_iq,
    p25_unit,
)

RATE = 48_000
SYSTEM = 23456

# ---------------------------------------------------------------- DMR tier III


def aloha(rng: np.random.Generator) -> Bits:
    """C_ALOHA, TS 102 361-4 7.1.1.1.1: any radio may call."""
    fields = (
        (0, 1), (0, 1), (1, 1), (1, 3), (0, 1), (0, 1), (0, 5), (0, 2),
        (int(rng.integers(1, 16)), 4), (1, 1), (3, 4), (SYSTEM, 16), (0, 24),
    )  # fmt: skip
    return csbk(0x19, np.concatenate([bits_of(value, size) for value, size in fields]))


def broadcast(rng: np.random.Generator) -> Bits:
    """C_BCAST: the system tells radios about itself."""
    fields = ((5, 5), (int(rng.integers(1 << 14)), 14), (1, 1), (3, 4), (SYSTEM, 16), (0, 24))
    return csbk(0x28, np.concatenate([bits_of(value, size) for value, size in fields]))


def make_dmr_tier3(rng: np.random.Generator, seconds: float) -> IQ:
    """Control in one time slot, the other idle."""
    control = [
        dmr_data(CSBK, aloha(rng) if index % 4 else broadcast(rng), BS_DATA)
        for index in range(int(seconds / 0.06) + 3)
    ]
    idle = [dmr_data(DATA_IDLE, IDLE, BS_DATA)] * len(control)
    return cut(rng, dmr_iq(dmr_downlink(rng, control, idle)), seconds, RATE, 2880)


# ---------------------------------------------------------------- P25

# TIA-102.BAAA-A 7.3: rows are the previous dibit, columns the present one
TRELLIS = ((0, 15, 12, 3), (4, 11, 8, 7), (13, 2, 1, 14), (9, 6, 5, 10))
# the two dibits that carry each point of the constellation
POINTS = (2, 10, 7, 15, 14, 6, 11, 3, 13, 5, 8, 0, 1, 9, 4, 12)


def p25_block(rng: np.random.Generator, opcode: int, last: bool) -> Bits:
    head = np.concatenate([bits_of(last << 7 | opcode, 8), bits_of(0, 8), bits_of(SYSTEM, 16)])
    head = np.concatenate([head, random_bits(rng, 48)])
    data = np.concatenate([head, bits_of(crc(head, 0x1021, 16) ^ 0xFFFF, 16)])
    return p25_encode(data)


def p25_encode(data: Bits) -> Bits:
    before, pairs = 0, []
    for now in [*(data[::2] * 2 + data[1::2]).tolist(), 0]:
        pairs.append(bits_of(POINTS[TRELLIS[before][now]], 4))
        before = now
    order = [index for start in range(4) for index in range(start, 49, 4)]
    return np.concatenate([pairs[index] for index in order])


def make_p25_control(rng: np.random.Generator, seconds: float) -> IQ:
    """Trunking signalling units of three blocks, without a gap."""
    parts = []
    for _ in range(int(seconds / 0.075) + 2):
        blocks = [p25_block(rng, opcode, opcode == 0x3D) for opcode in (0x3A, 0x3B, 0x3D)]
        parts.append(p25_unit(7, np.concatenate(blocks)))
    return cut(rng, p25_iq(np.concatenate(parts)), seconds, RATE, 3600)


# ---------------------------------------------------------------- MPT 1327


def mpt_checks(information: int) -> int:
    """15 bits of cyclic code with the last turned over, then a bit that makes the parity even."""
    rest = cyclic(information, 48, 15, 0xE815) ^ 1
    return rest << 1 | (information.bit_count() + rest.bit_count()) & 1


@cache
def mpt_system_word(system: int) -> int:
    """The word that ends in the sync word because 16 bits of it are chosen to make it so."""
    base = system << 32 | 0xAAAA
    wanted = mpt_checks(base) ^ 0xC4D7
    zero = mpt_checks(0)
    # each chosen bit turns over a fixed pattern of check bits, so solve for them one at a time
    rows: list[tuple[int, int]] = []
    for bit in range(16):
        effect, mark = mpt_checks(1 << (bit + 16)) ^ zero, 1 << bit
        for other, other_mark in rows:
            if effect ^ other < effect:
                effect, mark = effect ^ other, mark ^ other_mark
        if effect:
            rows.append((effect, mark))
            rows.sort(reverse=True)
    chosen = 0
    for effect, mark in rows:
        if wanted ^ effect < wanted:
            wanted, chosen = wanted ^ effect, chosen ^ mark
    assert wanted == 0
    information = base | chosen << 16
    return information << 16 | mpt_checks(information)


def mpt_address(rng: np.random.Generator) -> int:
    """An Aloha message for all radios."""
    fields = (
        (1, 1),
        (0, 7),
        (0, 13),
        (1, 1),
        (0, 3),
        (0, 2),
        (0, 3),
        (5, 4),
        (2, 3),
        (0, 2),
        (0, 5),
    )
    information = 0
    for value, size in fields:
        information = information << size | value
    information = information << 4 | int(rng.integers(1, 16))
    return information << 16 | mpt_checks(information)


def make_mpt1327(rng: np.random.Generator, seconds: float) -> IQ:
    """1,200 bit/s tones on an FM carrier: 1 is 1,200 Hz and 0 is 1,800 Hz."""
    parts = []
    for _ in range(int(seconds * 1200 / 128) + 3):
        parts += [bits_of(mpt_system_word(0x1ABC), 64), bits_of(mpt_address(rng), 64)]
    tones = np.repeat(np.where(np.concatenate(parts) == 1, 1200.0, 1800.0), 40)
    audio = np.sin(2 * np.pi * np.cumsum(tones) / RATE)
    return cut(rng, fm(1500.0 * audio, RATE), seconds, RATE, 5120)


# ---------------------------------------------------------------- EDACS


def make_edacs(rng: np.random.Generator, seconds: float) -> IQ:
    """Wide EDACS: 9,600 bit/s, two messages a frame, each sent three times."""
    parts = []
    for _ in range(int(seconds / 0.03) + 2):
        parts.append(bits_of(0x555557125555, 48))
        for _ in range(2):
            value = int(rng.integers(1 << 28))
            word = bits_of(value << 12 | cyclic(value, 28, 12, 0x1539), 40)
            parts += [word, 1 - word, word]
    iq = gfsk(np.concatenate(parts), 5, RATE, 3000.0, 0.5)
    return cut(rng, iq, seconds, RATE, 1440)


# ---------------------------------------------------------------- SmartNet


def smartnet_checks(data: Bits) -> int:
    value, step = 0x0393, 0x036E
    for bit in data.tolist():
        step = step >> 1 ^ 0x0225 if step & 1 else step >> 1
        value ^= step * bit
    return value


def smartnet_word(address: int, group: int, command: int) -> Bits:
    data = np.concatenate(
        [bits_of(address ^ 0x33C7, 16), bits_of(group ^ 1, 1), bits_of(command ^ 0x32A, 10)]
    )
    checks = bits_of(smartnet_checks(data), 10) ^ 1
    plain = np.concatenate([data, checks, np.zeros(1, np.uint8)])
    raw = np.stack([plain, plain ^ np.append(np.uint8(0), plain[:-1])], axis=1).ravel()
    return np.concatenate([bits_of(0xAC, 8), raw.reshape(19, 4).T.ravel()])


def make_smartnet(rng: np.random.Generator, seconds: float) -> IQ:
    words = [
        smartnet_word(int(rng.integers(1 << 16)), index % 2, int(rng.integers(1 << 10)))
        for index in range(int(seconds * 3600 / 84) + 3)
    ]
    iq = gfsk(np.concatenate(words), 10, 36_000, 2300.0, 0.5)
    return cut(rng, iq, seconds, 36_000, 840)


UHF = (430_000_000, 460_000_000)

GENERATORS = (
    Generator("dmr-tier3", RATE, 7600, UHF, make_dmr_tier3, 1.0, (str(SYSTEM),)),
    Generator("p25-control", RATE, 8400, UHF, make_p25_control, 1.0, (str(SYSTEM),)),
    Generator("mpt1327", RATE, 6000, UHF, make_mpt1327, 1.0, (str(0x1ABC),)),
    Generator("edacs", RATE, 11000, (450_000_000, 470_000_000), make_edacs, 1.0),
    Generator("smartnet", 36_000, 7000, (851_000_000, 869_000_000), make_smartnet, 1.0),
)


def mpt_traffic(rng: np.random.Generator, damaged: bool) -> IQ:
    """Traffic-channel sync followed by a checked word, with uneven gaps."""
    parts = []
    for length in (45, 59, 12, 25, 37):
        parts.extend(
            [
                rng.integers(0, 2, length),
                bits_of(0x3B28, 16),
                bits_of(mpt_address(rng) ^ int(damaged), 64),
            ]
        )
    tones = np.repeat(np.where(np.concatenate(parts), 1200.0, 1800.0), 40)
    return fm(1500.0 * np.sin(2 * np.pi * np.cumsum(tones) / RATE), RATE)


def tdma(
    *, damage: bool = False, mac: bytes = bytes.fromhex("00 40 00 12 34 00 07 00 00 21")
) -> IQ:
    from airsweeper.synth import fourfsk as tx

    frames = []
    for index in range(12):
        duid = (0xC6, 0xFF, 0xD1)[index % 3]
        size = {0xC6: 168, 0xFF: 144, 0xD1: 164}[duid]
        body = np.zeros(size, np.uint8)
        body[: 8 * len(mac)] = np.unpackbits(np.frombuffer(mac, np.uint8))
        if duid == 0xD1:
            body[-12:] = bits_of(0x293, 12)
        width, poly = (16, 0x1021) if duid == 0xD1 else (12, 0x897)
        check = crc(body, poly, width) ^ ((1 << width) - 1) ^ int(damage)
        coded = tx.reed_solomon(
            tx.sixes(np.concatenate([body, bits_of(check, width)])), 28, 6, 0x43
        )
        data = np.concatenate([bits_of(v, 6) for v in coded])
        block = np.zeros(320, np.uint8)
        block[[0, 1, 74, 75, 244, 245, 318, 319]] = bits_of(duid, 8)
        pos = (
            np.r_[2:74, 76:138, 180:244, 246:318] if duid == 0xFF else np.r_[2:74, 76:244, 246:318]
        )
        block[pos] = data[: len(pos)]
        frames.extend(
            [
                tx.ISCH_SYNC
                if index % 4 >= 2
                else tx.hex_bits(tx.ISCH_PLACES[index // 4 * 2 + index % 4]),
                block,
            ]
        )
    turns = np.cumsum(tx.dibits_to_levels(np.concatenate(frames))) * np.pi / 4
    taps = tx.spectrum_taps(lambda f: 0.5 + 0.5 * np.cos(np.pi * np.minimum(f / 7200, 1)), 8, 6000)
    return np.pad(tx.unit(tx.shape(np.exp(1j * turns), 8, taps)), 800)
