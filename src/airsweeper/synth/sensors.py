"""One real device protocol for each group of sensors.

None of these has a published standard. The layouts are those that the rtl_433 project documents for each device:
the Ambient Weather WH31E thermometer, Renault tyre sensors, PT2262 and EV1527 remote controls, the ERT standard
consumption message of utility meters, Honeywell 5800 door contacts and the RadioHead ASK library. Serial numbers and
readings are invented.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial

import numpy as np

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, gfsk

SERIAL = 0x5E57  # the invented number of every device here that has room for one
SHORT_SERIAL = 0x5E
RATE = 500_000
FOUR_TO_SIX = (13, 14, 19, 21, 22, 25, 26, 28, 35, 37, 38, 41, 42, 44, 50, 52)

type Packet = Callable[[np.random.Generator], IQ]


def _bits(data: Sequence[int]) -> Bits:
    return np.unpackbits(np.array(data, np.uint8))


def _halves(bits: Bits, one_first: bool) -> Bits:
    """Manchester code: a 1 becomes 10 when one_first, else 01."""
    first = bits if one_first else 1 - bits
    return np.stack([first, 1 - first], axis=1).ravel()


def _silence(seconds: float) -> IQ:
    return np.zeros(round(seconds * RATE), np.complex64)


def _keyed(levels: Bits, unit_s: float) -> IQ:
    """Carrier on for each 1, with edges of some microseconds as real transmitters have."""
    count = round(levels.size * unit_s * RATE)
    index = np.minimum((np.arange(count) / (unit_s * RATE)).astype(int), levels.size - 1)
    return np.convolve(levels[index], np.ones(5) / 5, "same").astype(np.complex64)


def _shifted(levels: Bits, unit_s: float, deviation_hz: float) -> IQ:
    sps = round(unit_s * RATE)
    return gfsk(levels, sps, RATE, deviation_hz, 0.0)


def weather(rng: np.random.Generator) -> IQ:
    data = [0x30, SHORT_SERIAL, 0x80 | int(rng.integers(1, 4)), *rng.integers(20, 90, 2).tolist()]
    data.append(crc(_bits(data), 0x31, 8))
    data.append(sum(data) & 0xFF)
    bits = _bits([0xAA] * 6 + [0x2D, 0xD4, *data, *rng.integers(0, 256, 4).tolist(), 0, 0])
    return _shifted(bits, 56e-6, 35_000)


def tyre(rng: np.random.Generator) -> IQ:
    data = [0xC1, *rng.integers(20, 90, 2).tolist(), SERIAL & 0xFF, SERIAL >> 8, 0, 0xFF, 0xFF]
    data.append(crc(_bits(data), 0x07, 8))
    chips = np.concatenate([_bits([0x55, 0x55, 0x55, 0x56]), _halves(_bits(data), one_first=True)])
    one = _shifted(np.append(chips, [0, 1, 0, 1]), 52e-6, 35_000)
    return np.concatenate([one, _silence(0.05)] * 3)


def remote(rng: np.random.Generator) -> IQ:
    code = [*bits_of(SERIAL, 16).tolist(), *bits_of(int(rng.integers(1, 255)), 8).tolist()]
    parts = [np.repeat([1, 0], [3, 1] if bit else [1, 3]) for bit in code]
    packet = np.concatenate([*parts, np.repeat([1, 0], [1, 31])]).astype(np.uint8)
    return _keyed(np.tile(packet, 6), 464e-6)


def meter(rng: np.random.Generator) -> IQ:
    fields = [
        (0, 2),
        (0, 1),
        (0, 2),
        (7, 4),
        (0, 2),
        (int(rng.integers(1 << 24)), 24),
        (SERIAL, 24),
    ]
    body = np.concatenate([bits_of(value, size) for value, size in fields])
    check = crc(np.concatenate([np.zeros(5, np.uint8), body]), 0x6F63, 16)
    bits = np.concatenate([bits_of(0x1F2A60, 21), body, bits_of(check, 16)])
    return _keyed(_halves(bits, one_first=True), 1 / 32_768)


def alarm(rng: np.random.Generator) -> IQ:
    data = [0x80, SERIAL >> 8, SERIAL & 0xFF, int(rng.choice([0x80, 0xA0, 0x04]))]
    check = crc(_bits(data), 0x8005, 16)
    chips = _halves(_bits([0xFF, 0xFE, *data, check >> 8, check & 0xFF]), one_first=False)
    return np.concatenate([_keyed(chips, 136e-6), _silence(0.02)] * 4)


def other(rng: np.random.Generator) -> IQ:
    data = [0, 0xFF, 0xFF, SHORT_SERIAL, 0, *rng.integers(0, 256, 8).tolist()]
    data[0] = len(data) + 2
    # this CRC runs from the lowest bit up, which is the plain one on reversed bytes
    reverse = np.unpackbits(np.array(data, np.uint8), bitorder="little")
    check = crc(reverse, 0x1021, 16, 0xFFFF) ^ 0xFFFF
    low_first = int("".join(str(b) for b in bits_of(check, 16)[::-1]), 2)
    data += [low_first & 0xFF, low_first >> 8]
    symbols = [0x2A] * 6 + [0x38, 0x2C]
    symbols += [FOUR_TO_SIX[n] for byte in data for n in (byte >> 4, byte & 15)]
    return _keyed(np.concatenate([bits_of(s, 6)[::-1] for s in symbols]), 500e-6)


def _wave(rng: np.random.Generator, seconds: float, packet: Packet) -> IQ:
    out = np.zeros(round(seconds * RATE), np.complex64)
    at = round(0.1 * RATE)
    while at < out.size:
        iq = packet(rng)[: out.size - at]
        out[at : at + iq.size] = iq
        at += iq.size + round(rng.uniform(0.3, 0.6) * RATE)
    return out


def _generator(kind: str, packet: Packet, width_hz: float, band_hz: tuple[int, int]) -> Generator:
    return Generator(
        f"sensor-{kind}",
        RATE,
        width_hz,
        band_hz,
        partial(_wave, packet=packet),
        min_seconds=1.0,
        markers=(str(SERIAL), f"{SERIAL:x}", f"{SHORT_SERIAL:02x}"),
    )


GENERATORS = (
    _generator("weather", weather, 110_000, (868_350_000, 868_350_000)),
    _generator("tyre", tyre, 120_000, (433_920_000, 433_920_000)),
    _generator("remote", remote, 12_000, (433_800_000, 434_000_000)),
    _generator("meter", meter, 100_000, (912_600_000, 919_800_000)),
    _generator("alarm", alarm, 40_000, (345_000_000, 345_000_000)),
    _generator("other", other, 15_000, (433_800_000, 434_000_000)),
)
