"""Generators for weather balloon transmitters (radiosondes).

No maker publishes its format. Frame layouts, rates and codes come from open research: the notes and
decoders of rs1729/RS and dbdexter-dev/sondedump, read for facts only. Frequency swings come from
data sheets where one gives it (RS41: 4.8 kHz peak to peak, iMet-4: 6 kHz) and otherwise from the
modulation indexes that the RS decoders use.

Built from those notes: sync words, frame lengths, line codes, block layout, block checksums and
error-correcting codes. Simplified: readings are random numbers, positions are zero, and the check
sequence inside the iMet-54 frame is random because its exact form is not settled. Serial numbers
are invented.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from numpy.typing import NDArray

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, fm, gfsk, unit

RATE = 48_000
SERIAL = 900_001


def low_first(data: bytes) -> Bits:
    return np.unpackbits(np.frombuffer(data, np.uint8), bitorder="little")


def high_first(data: bytes) -> Bits:
    return np.unpackbits(np.frombuffer(data, np.uint8))


def crc16(data: bytes, start: int) -> int:
    return crc(high_first(data), 0x1021, 16, start)


def noise(rng: np.random.Generator, count: int) -> bytes:
    return rng.integers(0, 256, count, dtype=np.uint8).tobytes()


def parity(message: bytes, field: int, roots: list[int]) -> bytes:
    """Reed-Solomon check bytes. The message and the result start with the highest power."""
    power = [1]
    for _ in range(254):
        value = power[-1] << 1
        power.append(value ^ field if value & 0x100 else value)
    log = {value: place for place, value in enumerate(power)}

    def times(a: int, b: int) -> int:
        return power[(log[a] + log[b]) % 255] if a and b else 0

    generator = [1]
    for root in roots:
        scaled = [0, *(times(g, power[root % 255]) for g in generator)]
        generator = [a ^ b for a, b in zip([*generator, 0], scaled, strict=True)]
    rest = [0] * len(roots)
    for byte in message:
        lead = byte ^ rest[0]
        rest = [a ^ times(lead, g) for a, g in zip([*rest[1:], 0], generator[1:], strict=True)]
    return bytes(rest)


def once_a_second(
    rng: np.random.Generator, seconds: float, rate: int, burst: Callable[[int], NDArray]
) -> IQ:
    """The transmitter is on for one frame in each second."""
    out = np.zeros(round(seconds * rate), np.complex64)
    at, number = int(rng.uniform(0.02, 0.3) * rate), 0
    while at < out.size:
        part = burst(number)[: out.size - at]
        out[at : at + part.size] = part
        at += rate
        number += 1
    return unit(out)


def flip(rng: np.random.Generator, bits: Bits) -> Bits:
    return bits ^ np.uint8(rng.integers(0, 2))


# Vaisala RS41

RS41_HEAD = bytes.fromhex("8635f44093df1a60")
RS41_MASK = bytes.fromhex(
    "96833e51b14908983205590ef944c6262160c2ea795d6da15469470cdce85cf1"
    "f776827f0799a22c937c3063f5102e61d0bcb4b606aaf423786e3baebf7b4cc1"
)


def rs41_frame(rng: np.random.Generator, number: int) -> bytes:
    def block(kind: int, body: bytes) -> bytes:
        return bytes([kind, len(body)]) + body + crc16(body, 0xFFFF).to_bytes(2, "little")

    status = number.to_bytes(2, "little") + b"TEST1   " + noise(rng, 13) + bytes([number % 51])
    body = b"\x0f" + b"".join(
        [
            block(0x79, status + noise(rng, 16)),
            block(0x7A, noise(rng, 0x2A)),
            block(0x7C, noise(rng, 0x1E)),
            block(0x7D, noise(rng, 0x59)),
            block(0x7B, bytes(0x15)),
            block(0x76, bytes(0x11)),
        ]
    )
    # two codes, over the even and the odd bytes, each filled up with zeros
    checks = b""
    for first in (0, 1):
        message = body[first::2].ljust(231, b"\0")
        checks += parity(message[::-1], 0x11D, list(range(24)))[::-1]
    plain = RS41_HEAD + checks + body
    return bytes(byte ^ RS41_MASK[place % 64] for place, byte in enumerate(plain))


def rs41(rng: np.random.Generator, seconds: float) -> IQ:
    first = int(rng.integers(100, 9000))
    lead = np.tile(np.array([0, 1], np.uint8), 160)

    def burst(number: int) -> NDArray:
        bits = np.concatenate([lead, low_first(rs41_frame(rng, first + number))])
        return gfsk(bits, RATE // 4800, RATE, 2400.0, 0.5)

    return once_a_second(rng, seconds, RATE, burst)


# Graw DFM


def hamming(nibbles: list[int]) -> Bits:
    """Extended Hamming code, four bits of data first, interleaved over the whole block."""
    words = []
    for nibble in nibbles:
        a, b, c, d = (nibble >> 3 & 1, nibble >> 2 & 1, nibble >> 1 & 1, nibble & 1)
        words.append([a, b, c, d, b ^ c ^ d, a ^ c ^ d, a ^ b ^ d, a ^ b ^ c])
    return np.array(words, np.uint8).T.ravel()


def dfm(rng: np.random.Generator, seconds: float) -> IQ:
    """Frames of 280 bits without a gap, each bit sent as two opposite halves."""
    rate = 50_000
    parts = []
    for number in range(int(seconds * 1250 / 280) + 3):
        channel = number % 7
        digits = f"{SERIAL:06d}" if channel == 6 else f"{int(rng.integers(0, 1 << 24)):06x}"
        parts += [bits_of(0x45CF, 16), hamming([channel, *(int(d, 16) for d in digits)])]
        for half in range(2):
            packet = (2 * number + half) % 9
            value = 0 if packet in (2, 3) else int(rng.integers(0, 1 << 48))
            nibbles = [value >> 4 * place & 15 for place in range(11, -1, -1)]
            parts.append(hamming([*nibbles, packet]))
    bits = np.concatenate(parts)
    chips = flip(rng, np.stack([bits ^ 1, bits], axis=1).ravel())
    skip = int(rng.integers(0, 560))
    iq = gfsk(chips[skip:], rate // 2500, rate, 2500.0, 0.5)
    return unit(iq[: round(seconds * rate)])


# Meteomodem M10 and M20


def modem_check(data: bytes) -> int:
    """The maker's own 16-bit check: each step mixes the byte with bits of the last value."""
    value = 0
    for byte in data:
        turned = (byte >> 1 | byte << 7) & 0xFF
        turned ^= turned >> 2
        even = (value ^ value >> 2 ^ value >> 4) & 1
        odd = (value >> 1 ^ value >> 3 ^ value >> 5) & 1
        low = value & 0x3F | even << 6 | odd << 7
        high = value >> 7 & 0xFF
        high ^= high >> 2
        value = (value & 0xFF) << 8 | (turned ^ low ^ high)
    return value


def modem_chips(data: bytes) -> Bits:
    """The level changes at the start of every bit, and in the middle of a one."""
    out = [1, 1, 0, 0] * 8 + [int(chip) for chip in "10011001100110010100110010011001"]
    level = out[-1]
    for bit in high_first(data).tolist():
        first = level ^ 1
        level = first ^ bit
        out += [first, level]
    return np.array(out, np.uint8)


def m10(rng: np.random.Generator, seconds: float) -> IQ:
    rate = 48_080  # five samples at 9616 baud

    def burst(number: int) -> NDArray:
        body = bytes([0x64, 0x9F]) + noise(rng, 12) + bytes(12) + noise(rng, 66)
        body += SERIAL.to_bytes(5, "big") + bytes([number & 0xFF, 0])
        chips = modem_chips(body + modem_check(body).to_bytes(2, "big"))
        return gfsk(flip(rng, chips), 5, rate, 5000.0, 1.0)

    return once_a_second(rng, seconds, rate, burst)


def m20(rng: np.random.Generator, seconds: float) -> IQ:
    def burst(number: int) -> NDArray:
        body = bytes([0x45, 0x20]) + noise(rng, 16) + SERIAL.to_bytes(3, "big")
        body += bytes([number & 0xFF]) + noise(rng, 6) + bytes(8) + noise(rng, 32)
        chips = modem_chips(body + modem_check(body).to_bytes(2, "big"))
        return gfsk(flip(rng, chips), 5, RATE, 5000.0, 1.0)

    return once_a_second(rng, seconds, RATE, burst)


# InterMet iMet


def eight_n_one(data: bytes) -> Bits:
    """A zero, eight bits with the least significant first, and a one."""
    edge = np.ones((len(data), 1), np.uint8)
    return np.concatenate([edge ^ 1, low_first(data).reshape(-1, 8), edge], axis=1).ravel()


def imet4(rng: np.random.Generator, seconds: float) -> IQ:
    """Two packets each second as audio tones of 1200 Hz (one, idle) and 2200 Hz (zero)."""
    parts = [np.ones(int(rng.integers(20, 300)), np.uint8)]
    for number in range(int(seconds) + 1):
        place = b"\x01\x02" + bytes(8) + (5000).to_bytes(2, "little") + bytes([0, 12, 0, number])
        readings = b"\x01\x04" + (number + 100).to_bytes(2, "little") + noise(rng, 14)
        data = b"".join(p + crc16(p, 0x1D0F).to_bytes(2, "big") for p in (place, readings))
        bits = eight_n_one(data)
        parts += [bits, np.ones(1200 - bits.size, np.uint8)]
    tones = np.where(np.repeat(np.concatenate(parts), RATE // 1200) > 0, 1200.0, 2200.0)
    audio = np.sin(2 * np.pi * np.cumsum(tones) / RATE)[: round(seconds * RATE)]
    return unit(fm(audio * 3000.0, RATE))


def imet54(rng: np.random.Generator, seconds: float) -> IQ:
    def burst(number: int) -> NDArray:
        body = SERIAL.to_bytes(4, "big") + (1000 * number).to_bytes(4, "big")
        body += bytes(12) + noise(rng, 76)
        words = []
        for nibble in (part for byte in body for part in (byte >> 4, byte & 15)):
            a, b, c, d = (nibble & 1, nibble >> 1 & 1, nibble >> 2 & 1, nibble >> 3 & 1)
            words.append([a ^ b ^ d, a ^ c ^ d, a, b ^ c ^ d, b, c, d, a ^ b ^ c])
        blocks = np.array(words, np.uint8).reshape(-1, 8, 8).transpose(0, 2, 1)
        coded = np.packbits(blocks.ravel(), bitorder="little").tobytes()
        bits = eight_n_one(b"\x00\x55" * 10 + b"\x24" * 4 + b"\x42" + coded)
        return gfsk(bits, RATE // 4800, RATE, 2000.0, 1.0)

    return once_a_second(rng, seconds, RATE, burst)


def imet(rng: np.random.Generator, seconds: float) -> IQ:
    """Either of the two kinds in use, which share little but the maker."""
    return (imet4 if rng.random() < 0.5 else imet54)(rng, seconds)


# Lockheed Martin LMS6


def lms6(rng: np.random.Generator, seconds: float) -> IQ:
    """A frame each second, cut into blocks with check bytes, then sent through a rate 1/2 code."""
    stream = b""
    for number in range(int(seconds) + 4):
        body = b"\x24\x54\x00\x00" + SERIAL.to_bytes(4, "big") + number.to_bytes(2, "big")
        body += noise(rng, 4) + bytes(16) + noise(rng, 191)
        stream += body + crc16(body, 0).to_bytes(2, "big") + b"\xca" * 38
    data = b""
    for start in range(0, len(stream) - 222, 223):
        message = stream[start : start + 223]
        data += b"\x00\x58\xf3\x3f\xb8" + message
        data += parity(message, 0x187, [11 * place for place in range(112, 144)])
    bits = low_first(data).astype(np.int64)
    first = np.convolve(bits, [1, 1, 1, 1, 0, 0, 1])[: bits.size] % 2
    second = np.convolve(bits, [1, 0, 1, 1, 0, 1, 1])[: bits.size] % 2
    chips = np.stack([first, 1 - second], axis=1).ravel().astype(np.uint8)
    skip = int(rng.integers(64, 4160))
    iq = gfsk(flip(rng, chips)[skip:], RATE // 4800, RATE, 2200.0, 1.0)
    return unit(iq[: round(seconds * RATE)])


# Meisei iMS-100 and RS-11G


def meisei_word(first: int, second: int) -> Bits:
    """Two numbers of 16 bits, each with an odd parity bit, then 12 check bits of a BCH code."""
    bits: list[int] = []
    for value in (first, second):
        bits += [*bits_of(value, 16).tolist(), 1 - value.bit_count() % 2]
    data = np.array(bits, np.uint8)
    return np.concatenate([data, bits_of(crc(data, 0x539, 12, 0), 12)])


def meisei(rng: np.random.Generator, seconds: float) -> IQ:
    """Four blocks of 300 bits a second. The level changes at every bit, and inside a zero."""
    parts = []
    for number in range(int(4 * seconds) + 5):
        values = [int(value) for value in rng.integers(0, 1 << 16, 12)]
        parts.append(bits_of(0xFB6230 if number % 2 else 0x049DCE, 24))
        parts += [meisei_word(*values[at : at + 2]) for at in range(0, 12, 2)]
    bits = np.concatenate(parts).astype(np.int64)
    changes = np.stack([np.ones_like(bits), 1 - bits], axis=1).ravel()
    chips = (np.cumsum(changes) % 2).astype(np.uint8)
    skip = int(rng.integers(0, 600))
    iq = gfsk(chips[skip:], RATE // 2400, RATE, 3000.0, 1.2)
    return unit(iq[: round(seconds * RATE)])


BAND = (400_100_000, 405_900_000)
MARKERS = (str(SERIAL),)

GENERATORS = (
    Generator("rs41", RATE, 8_000, BAND, rs41, min_seconds=2.5, markers=("TEST1",)),
    Generator("dfm", 50_000, 7_200, BAND, dfm, min_seconds=1.0, markers=MARKERS),
    Generator("m10", 48_080, 20_000, BAND, m10, min_seconds=2.5, markers=MARKERS),
    Generator("m20", RATE, 20_000, BAND, m20, min_seconds=2.5, markers=MARKERS),
    Generator("imet", RATE, 9_300, BAND, imet, min_seconds=2.5, markers=MARKERS),
    Generator("lms6", RATE, 9_100, BAND, lms6, min_seconds=2.5, markers=MARKERS),
    Generator("meisei", RATE, 9_600, BAND, meisei, min_seconds=1.0, markers=MARKERS),
)
