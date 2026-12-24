"""LoRa packets, also with the settings of Meshtastic, MeshCore and LoRaWAN.

The chirps follow Semtech AN1200.22 and US patent 7,791,415. The header, checksum, whitening, Hamming code,
interleaver and Gray mapping are those worked out in "From Demodulation to Decoding: Toward Complete LoRa PHY
Understanding and Implementation" (Xu et al., 2022) and its MIT-licensed program LoRaPHY. The Meshtastic sync word,
preamble length and presets are those of the Meshtastic firmware (RadioLibInterface.h, RadioInterface.h, MeshRadio.h),
the settings of MeshCore those of its firmware (platformio.ini, CustomSX1262.h). LoRaWAN is as in RP002-1.0.3 of the
LoRa Alliance. The short factors use full-rate header symbols and two extra up-chirps.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial

import numpy as np
from numpy.typing import NDArray

from airsweeper.synth.base import IQ, Generator, crc

LORAWAN_SYNC = 0x34
MESHTASTIC_SYNC = 0x2B
PRIVATE_SYNC = 0x12
OVERSAMPLE = 2  # samples for each chip
# Each row lists which of the 12 header bits go into one bit of the header checksum.
HEADER_CHECK = ("111100000000", "100011100001", "010010011010", "001001010111", "000100101111")


def _whitening(count: int) -> list[int]:
    """Output of the shift register x^8 + x^6 + x^5 + x^4 + 1 that starts at all ones."""
    state, out = 0xFF, []
    for _ in range(count):
        out.append(state)
        fed_back = (state >> 7 ^ state >> 5 ^ state >> 4 ^ state >> 3) & 1
        state = (state << 1 | fed_back) & 0xFF
    return out


def _checksum(payload: Sequence[int]) -> list[int]:
    """CRC-16 over all but the last two bytes, which are then mixed in; low byte first."""
    bits = np.unpackbits(np.array(payload[:-2], np.uint8))
    value = crc(bits, 0x1021, 16) ^ payload[-1] ^ payload[-2] << 8
    return [value & 0xFF, value >> 8]


def _header(length: int, code_rate: int) -> list[int]:
    nibbles = [length >> 4, length & 15, code_rate << 1 | 1]
    bits = [nibble >> shift & 1 for nibble in nibbles for shift in (3, 2, 1, 0)]
    check = [
        sum(b for b, use in zip(bits, row, strict=True) if use == "1") % 2 for row in HEADER_CHECK
    ]
    return [*nibbles, check[0], check[1] << 3 | check[2] << 2 | check[3] << 1 | check[4]]


def _hamming(nibble: int, code_rate: int) -> list[int]:
    """The four data bits, lowest first, then code_rate parity bits."""
    a, b, c, d = (nibble >> i & 1 for i in range(4))
    if code_rate == 1:
        return [a, b, c, d, a ^ b ^ c ^ d]
    return [a, b, c, d, a ^ b ^ c, b ^ c ^ d, a ^ b ^ d, a ^ c ^ d][: 4 + code_rate]


def _interleave(words: list[list[int]]) -> list[int]:
    """Symbol j takes bit j of every codeword, along a diagonal."""
    rows = len(words)
    return [sum(words[(i + j) % rows][j] << i for i in range(rows)) for j in range(len(words[0]))]


def _ungray(value: int) -> int:
    out = value
    while value := value >> 1:
        out ^= value
    return out


def symbols(payload: Sequence[int], factor: int, bandwidth_hz: int, code_rate: int) -> list[int]:
    """The data symbols of a packet with an explicit header and a checksum."""
    size = 1 << factor
    slow = size / bandwidth_hz > 0.016  # long symbols carry two bits fewer, to allow for drift
    data = [byte ^ key for byte, key in zip(payload, _whitening(len(payload)), strict=True)]
    data += _checksum(payload)
    nibbles = _header(len(payload), code_rate)
    nibbles += [n for byte in data for n in (byte & 15, byte >> 4)]
    header_rows = factor - 2 if factor >= 7 else factor
    rows = factor - 2 * slow
    while len(nibbles) < header_rows or (len(nibbles) - header_rows) % rows:
        nibbles.append(15)
    out = [
        ((4 if factor >= 7 else 1) * _ungray(s) + 1) % size
        for s in _interleave([_hamming(n, 4) for n in nibbles[:header_rows]])
    ]
    for start in range(header_rows, len(nibbles), rows):
        block = _interleave([_hamming(n, code_rate) for n in nibbles[start : start + rows]])
        out += [(4 * _ungray(s) + 1) % size if slow else (_ungray(s) + 1) % size for s in block]
    return out


def packet(
    payload: Sequence[int],
    factor: int,
    bandwidth_hz: int,
    sync: int,
    preamble: int = 8,
    code_rate: int = 1,
) -> NDArray[np.complex64]:
    """Preamble, two sync symbols, two and a quarter down-chirps, then the data, at 2 samples a chip."""
    size = 1 << factor
    ramp = (np.arange(size * OVERSAMPLE) + 0.5) / OVERSAMPLE / size

    def up(symbol: int) -> NDArray[np.float64]:
        return (ramp + symbol / size) % 1.0 - 0.5

    down = 0.5 - ramp
    parts = [up(0)] * preamble
    parts += [up((sync >> 4) * 8), up((sync & 15) * 8)]
    parts += [down, down, down[: down.size // 4]]
    if factor < 7:
        parts += [up(0), up(0)]
    parts += [up(s) for s in symbols(payload, factor, bandwidth_hz, code_rate)]
    turns = np.cumsum(np.concatenate(parts)) / OVERSAMPLE
    return np.exp(2j * np.pi * (turns % 1.0)).astype(np.complex64)


def transmissions(
    rng: np.random.Generator,
    seconds: float,
    bandwidth_hz: int,
    factors: tuple[int, ...],
    sync: int,
    preamble: int,
    inverted: bool = False,
) -> IQ:
    """Packets of random (that is, encrypted) bytes with random pauses between them."""
    rate = bandwidth_hz * OVERSAMPLE
    out = np.zeros(round(seconds * rate), np.complex64)
    at = round(0.05 * rate)
    while at < out.size:
        payload = rng.integers(0, 256, int(rng.integers(14, 28))).tolist()
        iq = packet(payload, int(rng.choice(factors)), bandwidth_hz, sync, preamble)
        part = iq[: out.size - at]
        out[at : at + part.size] = np.conj(part) if inverted else part
        at += iq.size + round(rng.uniform(0.2, 0.5) * rate)
    return out


def make(
    type_id: str,
    bandwidth_hz: int,
    factors: tuple[int, ...],
    sync: int,
    preamble: int,
    band_hz: tuple[int, int],
    inverted: bool = False,
) -> Generator:
    wave: Callable[[np.random.Generator, float], IQ] = partial(
        transmissions,
        bandwidth_hz=bandwidth_hz,
        factors=factors,
        sync=sync,
        preamble=preamble,
        inverted=inverted,
    )
    return Generator(
        type=type_id,
        rate_hz=bandwidth_hz * OVERSAMPLE,
        width_hz=bandwidth_hz,
        band_hz=band_hz,
        make=wave,
        min_seconds=1.0,
    )


GENERATORS = (
    make("lora", 125_000, (5, 6, 7, 8, 9, 10), PRIVATE_SYNC, 12, (867_100_000, 868_500_000)),
    make("meshtastic", 250_000, (11,), MESHTASTIC_SYNC, 16, (869_525_000, 869_525_000)),
    make("meshcore", 62_500, (8,), PRIVATE_SYNC, 16, (869_618_000, 869_618_000)),
    make("lorawan", 125_000, (7, 8, 9, 10), LORAWAN_SYNC, 8, (868_300_000, 868_300_000)),
)
