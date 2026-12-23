"""Signals from satellites, and the distress beacons that satellites listen for.

Sources: CCSDS 131.0-B (sync marker, randomiser, Reed-Solomon (255,223), convolutional code) with
the Meteor-M settings listed in SatDump's Meteor-M.json (OQPSK at 72 and 80 ksymbol/s, NRZ-M,
interleave 4, roll-off 0.5); the Inmarsat-C TDM channel as described in the FELCOM 12 manual (64
rows of 162 symbols, unique word in the first two columns) with the unique word as listed in
inmarsatc; the Iridium burst start as listed in gr-iridium; and Cospas-Sarsat C/S T.001 for 406 MHz
beacons.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from airsweeper.synth.base import (
    IQ,
    Bits,
    Generator,
    bits_of,
    crc,
    random_bits,
    rrc_taps,
    shape,
    unit,
)


def convolve(bits: Bits) -> Bits:
    """Rate 1/2, constraint length 7, polynomials 171 and 133 (octal); two output bits for each
    input bit.
    """
    first = np.convolve(bits, [1, 1, 1, 1, 0, 0, 1])[: bits.size] % 2
    second = np.convolve(bits, [1, 0, 1, 1, 0, 1, 1])[: bits.size] % 2
    return np.stack([first, second], axis=1).ravel().astype(np.uint8)


def _field() -> tuple[NDArray[np.int64], NDArray[np.int64]]:
    """Powers and logarithms in GF(256) with x^8 + x^7 + x^2 + x + 1."""
    powers, logs = np.zeros(510, np.int64), np.zeros(256, np.int64)
    value = 1
    for i in range(255):
        powers[i] = powers[i + 255] = value
        logs[value] = i
        value = value << 1 ^ (0x187 if value & 0x80 else 0)
    return powers, logs


def reed_solomon(data: NDArray[np.int64]) -> NDArray[np.int64]:
    """The 32 check bytes of (255,223) for each row of 223 bytes; roots are powers 112 to 143 of
    x^11.
    """
    powers, logs = _field()

    def times(a: NDArray[np.int64], b: int) -> NDArray[np.int64]:
        return np.where((a > 0) & (b > 0), powers[(logs[a] + logs[b]) % 255], 0)

    generator = np.array([1], np.int64)
    for j in range(112, 144):
        root = int(powers[11 * j % 255])
        generator = np.append(generator, 0) ^ np.append(0, times(generator, root))
    state = np.zeros((data.shape[0], 32), np.int64)
    for column in range(223):
        feedback = data[:, column] ^ state[:, 0]
        state = np.roll(state, -1, axis=1)
        state[:, -1] = 0
        for i in range(32):
            state[:, i] ^= times(feedback, int(generator[i + 1]))
    return state


def _randomiser(count: int) -> Bits:
    """x^8 + x^7 + x^5 + x^3 + 1, started with ones."""
    register = [1] * 8
    out = []
    for _ in range(255):
        out.append(register[0])
        register = [*register[1:], register[0] ^ register[3] ^ register[5] ^ register[7]]
    return np.resize(np.array(out, np.uint8), count)


def weather(rng: np.random.Generator, seconds: float, symbols_a_second: int) -> IQ:
    """LRPT frames of 1,024 bytes, coded and sent as offset QPSK at 4 samples a symbol."""
    needed = int(seconds * symbols_a_second) + 20
    frames = needed // 8192 + 1
    data = rng.integers(0, 256, (frames, 4, 223))
    check = reed_solomon(data.reshape(-1, 223)).reshape(frames, 4, 32)
    words = np.concatenate([data, check], axis=2).transpose(0, 2, 1).reshape(frames, 1020)
    body = np.unpackbits(words.astype(np.uint8), axis=1) ^ _randomiser(8160)
    marker = np.tile(bits_of(0x1ACFFC1D, 32), (frames, 1))
    bits = np.concatenate([marker, body], axis=1).ravel()
    bits = (np.cumsum(bits) % 2).astype(np.uint8)  # NRZ-M
    coded = convolve(bits)[: 2 * needed].astype(float) * 2 - 1
    taps = rrc_taps(4, 0.5, 12)
    i, q = shape(coded[::2], 4, taps), shape(coded[1::2], 4, taps)
    iq = i[2:] + 1j * q[:-2]  # Q is half a symbol late
    return unit(iq[: round(seconds * 4 * symbols_a_second)])


def lrpt(rng: np.random.Generator, seconds: float) -> IQ:
    return weather(rng, seconds, 72_000)


def lrpt_80k(rng: np.random.Generator, seconds: float) -> IQ:
    return weather(rng, seconds, 80_000)


STD_C_WORD = 0x07EACDDA4E2F28C2


def inmarsat_c(rng: np.random.Generator, seconds: float) -> IQ:
    """TDM frames of 10,368 symbols. The 639 bytes in a frame are random, not real packets."""
    count = int(seconds * 1200) + 20
    symbols: list[NDArray] = []
    while sum(s.size for s in symbols) < count + 10_368:
        bits = np.concatenate([random_bits(rng, 5112), np.zeros(8, np.uint8)])
        block = convolve(bits).reshape(160, 64).T  # written column by column
        order = np.arange(64) * 23 % 64
        word = np.repeat(bits_of(STD_C_WORD, 64)[:, None], 2, axis=1)
        symbols.append(np.concatenate([word, block[order]], axis=1).ravel())
    first = int(rng.integers(0, 10_368))
    levels = np.concatenate(symbols)[first : first + count] * 2.0 - 1.0
    iq = shape(levels, 10, rrc_taps(10, 0.6, 12))
    return unit(iq[: round(seconds * 12_000)].astype(np.complex64))


IRIDIUM_WORD = (0, 2, 2, 2, 2, 0, 0, 0, 2, 0, 0, 2)  # from the satellite


def iridium(rng: np.random.Generator, seconds: float) -> IQ:
    """One traffic burst from the satellite in every 90 ms frame: 16 equal symbols, unique word, 151
    of data.
    """
    sps, rate = 8, 200_000
    out = np.zeros(round(seconds * rate), np.complex64)
    taps = rrc_taps(sps, 0.4, 12)
    first = round((0.005 + 0.06 * rng.random()) * rate)
    for start in range(first, out.size, round(0.09 * rate)):
        turns = np.concatenate([np.zeros(16, int), IRIDIUM_WORD, np.zeros(151, int)])
        turns[28:] = (turns[27] + np.cumsum(rng.integers(0, 4, 151))) % 4
        burst = shape(np.pad(np.exp(0.5j * np.pi * turns), 8), sps, taps)
        burst = burst * np.exp(2j * np.pi * rng.random())
        part = burst[: out.size - start]
        out[start : start + part.size] = part
    return unit(out)


def beacon_message(long: bool) -> Bits:
    """A user-protocol message from a test beacon (protocol 111) in an unassigned country, in
    self-test mode.
    """
    first = np.concatenate(
        [
            [int(long), 1],
            bits_of(BEACON_COUNTRY, 10),
            [1, 1, 1],
            bits_of(BEACON_NUMBER, 46),
        ]
    ).astype(np.uint8)
    out = [np.ones(15, np.uint8), bits_of(0b011010000, 9), first]
    # x^21 + x^18 + x^17 + x^15 + x^14 + x^12 + x^11 + x^8 + x^7 + x^6 + x^5 + x + 1
    out.append(bits_of(crc(first, 0b001101101100111100011, 21), 21))
    if long:
        second = bits_of(0b10101100111000111100001111, 26)
        # x^12 + x^10 + x^8 + x^5 + x^4 + x^3 + 1
        out += [second, bits_of(crc(second, 0b010100111001, 12), 12)]
    else:
        out.append(bits_of(0b010101, 6))
    return np.concatenate(out)


BEACON_COUNTRY = 999
BEACON_NUMBER = 0x15A5A5A5A5A5
BEACON_ID = (
    f"{(1 << 59 | BEACON_COUNTRY << 49 | 0b111 << 46 | BEACON_NUMBER) & ((1 << 60) - 1):015X}"
)


def _beacon(rng: np.random.Generator, seconds: float, long: bool) -> IQ:
    """160 ms of carrier, then biphase-L phase modulation of 1.1 radian at 400 bit/s, every 50 s."""
    rate = 24_000
    halves = np.repeat(beacon_message(long).astype(float) * 2 - 1, 2) * np.tile(
        [1.0, -1.0], 144 if long else 112
    )
    phase = np.concatenate([np.zeros(round(0.16 * rate)), np.repeat(halves, rate // 800)])
    edge = np.hanning(round(150e-6 * rate) + 3)[1:-1]  # rise time 150 us
    phase = np.convolve(phase, edge / edge.sum(), mode="same")
    burst = np.exp(1.1j * phase + 2j * np.pi * rng.random())
    out = np.zeros(round(seconds * rate), np.complex64)
    for start in range(round(0.2 * rate), out.size, 50 * rate):
        part = burst[: out.size - start]
        out[start : start + part.size] = part
    return out


def beacon(rng: np.random.Generator, seconds: float) -> IQ:
    return _beacon(rng, seconds, long=True)


def beacon_short(rng: np.random.Generator, seconds: float) -> IQ:
    return _beacon(rng, seconds, long=False)


BEACONS = (406_022_000, 406_078_000)

GENERATORS = (
    Generator("lrpt", 288_000.0, 90_000.0, (137_095_000, 137_905_000), lrpt),
    Generator("inmarsat-c", 12_000.0, 1_600.0, (1_537_000_000, 1_541_500_000), inmarsat_c, 4.0),
    Generator("iridium", 200_000.0, 30_000.0, (1_616_200_000, 1_626_300_000), iridium),
    Generator(
        "beacon-406",
        24_000.0,
        5_000.0,
        BEACONS,
        beacon,
        markers=(str(BEACON_COUNTRY), str(BEACON_NUMBER), f"{BEACON_NUMBER:X}", BEACON_ID),
    ),
)

# Other forms of the same types, for the tests.
LRPT_80K = Generator("lrpt", 320_000.0, 100_000.0, (137_095_000, 137_905_000), lrpt_80k)
BEACON_SHORT = Generator("beacon-406", 24_000.0, 5_000.0, BEACONS, beacon_short)
