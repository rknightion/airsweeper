"""Synthetic Wize LD1200 (Regional Parameters v1.2 §4.7), PN9 (TI DN509) and ISO/IEC 13239 frames."""

from __future__ import annotations

from functools import partial

import numpy as np
from scipy import ndimage, signal

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, fm, gfsk
from airsweeper.synth.hdlc import frame
from airsweeper.synth.srd import repeat

RATE = 48_000


def _parity(data: Bits) -> Bits:
    """Each set data bit adds four circularly shifted 16-bit words (tables 9 and 10)."""
    seeds = (
        (0xC23C, 0xB311, 0x712C, 0xBD07),
        (0x2E9B, 0xEC1E, 0xC284, 0x706F),
        (0x8572, 0x62A3, 0xE7D0, 0xEF87),
        (0xDAA6, 0x4ED5, 0x9472, 0xF9F8),
    )
    parity = 0
    for index in np.flatnonzero(data).tolist():
        group, shift = divmod(index ^ 7, 16)
        for i, word in enumerate(seeds[group]):
            rotated = (word << shift | word >> (16 - shift)) & 0xFFFF
            parity ^= rotated << (48 - 16 * i)
    return np.unpackbits(np.frombuffer(parity.to_bytes(8, "little"), np.uint8))[
        : 32 + data.size // 2
    ]


def wize(rng: np.random.Generator, *, length: int = 63, fault: str = "") -> IQ:
    """Make up the whole body. No link layer fields are needed."""
    data = np.unpackbits(np.array([length, *rng.bytes(length)], np.uint8))
    check = crc(data, 0x87, 8) ^ 0xFF ^ int(fault == "crc")
    bits = np.concatenate([data, bits_of(check, 8)])
    parts = []
    for size in [8] * 4 + [7] * 3 if length == 51 else [8] * 2 + [7] * 7:
        block, bits = bits[: 8 * size], bits[8 * size :]
        parts.extend([block, _parity(block)])
        if len(parts) == 2:
            parts.append(bits_of(0x647A, 16))
    body = np.concatenate(parts)
    if fault == "parity":
        body[-1] ^= 1
    if fault == "midamble":
        body[131] ^= 1
    register = 0xB95
    for i in range(body.size):
        if not 128 <= i < 144:
            body[i] ^= register >> 11
        feedback = (register >> 5 ^ register >> 7 ^ register >> 10 ^ register >> 11) & 1
        register = register << 1 & 0xFFF | feedback
    lead = np.unpackbits(np.array([0x88] * 15 + [0x87], np.uint8))
    symbols = np.diff(np.concatenate([[0], lead, body])) & 1
    return gfsk(symbols.astype(np.uint8), 20, RATE, 600, 0.53)


def pn9(rng: np.random.Generator, *, fault: str = "") -> IQ:
    """F68D and 670 octets from a nine-stage register, high bit of each octet first."""
    register = 511
    data = []
    for _ in range(670):
        data.append(register & 255)
        for _ in range(8):
            register = register >> 1 | ((register ^ register >> 5) & 1) << 8
    if fault == "order":
        data = [int(f"{value:08b}"[::-1], 2) for value in data]
    if fault == "tail":
        data[-100:] = rng.bytes(100)
    bits = np.unpackbits(np.array([0xF6, 0x8D, *data], np.uint8))
    return gfsk(bits, 20, RATE, 2350, 0)


def four_level(
    rng: np.random.Generator,
    seconds: float,
    *,
    fault: str = "",
    length: int = 24,
    deviation: float = 1.0,
    gaussian: bool = False,
) -> IQ:
    """Scrambled HDLC over four tones, with flags between frames."""
    count = round(seconds * RATE)
    flags = np.tile(bits_of(0x7E, 8), 120)
    blocks = [flags]
    size = flags.size
    while size < count / 5 + 2:
        body = frame(rng.bytes(length))
        if fault == "fcs":
            body[0] ^= 1
        blocks.extend([body, flags])
        size += body.size + flags.size
    encoded = [0] * 17
    for bit in np.concatenate(blocks).tolist():
        encoded.append(bit ^ encoded[-12] ^ encoded[-17])
    bits = np.array(encoded[17 : 17 + 2 * (size // 2)], np.uint8)
    tones = np.array([3.0, -3.0, 1.0, -1.0])[2 * bits[::2] + bits[1::2]]
    if gaussian:
        shaped = ndimage.gaussian_filter1d(np.repeat(570 * tones, 10), 2)
    else:
        # Approximate a root-raised-cosine pulse with 0.225 roll-off.
        # Drive the filter with impulses. Holding the tones for a whole
        # symbol would introduce a second, rectangular pulse shape.
        t = np.arange(-120, 121) / 10
        alpha = 0.225  # No sample falls on the poles at ±1/(4 alpha).
        pulse = (
            (1 - alpha) * np.sinc(t * (1 - alpha))
            + 4 * alpha / np.pi * np.cos(np.pi * t * (1 + alpha))
        ) / (1 - (4 * alpha * t) ** 2)
        shaped = signal.upfirdn(pulse, 550 * tones, up=10)[120:]
    return fm(deviation * shaped[:count], RATE)


def ffsk(rng: np.random.Generator, *, bad: bool = False) -> IQ:
    bits = np.r_[
        np.tile([1, 0], 40), bits_of(0xC4D7 if bad else 0x3B28, 16), rng.integers(2, size=144)
    ]
    tones = np.repeat(np.where(bits, 1200, 1800), 40)
    return fm(1800 * np.sin(2 * np.pi * np.cumsum(tones) / RATE), RATE)


def pulse_train(rng: np.random.Generator, *, bad: bool = False) -> IQ:
    # A short start, 12 pulse widths and a gap, repeated on the same grid.
    word = rng.integers(2, size=12)
    clock = np.arange(round(24 * 6 * RATE / 472.2)) * 472.2 / RATE
    index = clock.astype(int) % 24
    if bad:
        word = np.tile(word, (6, 1))
        word[1::2] ^= 1
        values = word[(clock.astype(int) // 24) % 6, np.clip(index - 1, 0, 11)]
    else:
        values = word[np.clip(index - 1, 0, 11)]
    widths = np.where((index > 0) & (values > 0), 0.63, 0.30)
    high = (index < 13) & (clock % 1 >= 1 - widths)
    return fm(np.where(high, 3300, -1200), RATE)


GENERATORS = (
    Generator(
        "ffsk-3b28",
        RATE,
        9500,
        (450_000_000, 470_000_000),
        partial(repeat, rate_hz=RATE, burst=ffsk, pause_s=(0.6, 0.8)),
    ),
    Generator(
        "pulse-12",
        RATE,
        10500,
        (450_000_000, 470_000_000),
        partial(repeat, rate_hz=RATE, burst=pulse_train, pause_s=(0.6, 0.8)),
    ),
    Generator(
        "wize-ld1200",
        RATE,
        4000,
        (169_400_000, 169_475_000),
        partial(repeat, rate_hz=RATE, burst=wize, pause_s=(1.0, 2.0)),
    ),
    Generator(
        "pn9-2400",
        RATE,
        9500,
        (450_000_000, 470_000_000),
        partial(repeat, rate_hz=RATE, burst=pn9, pause_s=(1.0, 2.0)),
        2.5,
    ),
    Generator("telemetry-4fsk", RATE, 10000, (450_000_000, 470_000_000), four_level),
)
