"""Generators for signals that use HDLC frames: AIS, AX.25 packet at 1200 and 9600 baud, and APRS.

AIS follows ITU-R M.1371-6: annex 2 for the packet, annex 7 for messages 1, 5 and 14. Packet radio
follows AX.25 version 2.2. The 9600 baud modem is the one described by G3RUH ("9600 Baud Packet
Radio Modem Design", 1988), and the APRS payloads follow the APRS Protocol Reference 1.2.

Every station here is invented. Positions are the "not available" values of the standards, or zero.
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
    fm,
    gfsk,
    random_bits,
    rrc_taps,
    unit,
)

RATE = 48_000
FLAG = np.array([0, 1, 1, 1, 1, 1, 1, 0], np.uint8)
AIS_STATIONS = (999_000_001, 999_000_002, 999_000_003)
AIS_TEXT = (
    "TEST1 TEST2 SAFETY TEXT."  # a multiple of four characters keeps the message in whole bytes
)


def fcs(data: bytes) -> bytes:
    """Frame check sequence of ISO/IEC 13239, in the order it is sent."""
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = value >> 1 ^ (0x8408 if value & 1 else 0)
    return (value ^ 0xFFFF).to_bytes(2, "little")


def frame(data: bytes) -> Bits:
    """The bits between two flags: least significant bit first, with a zero after five ones."""
    out: list[int] = []
    ones = 0
    for bit in np.unpackbits(np.frombuffer(data + fcs(data), np.uint8), bitorder="little").tolist():
        out.append(bit)
        ones = ones + 1 if bit else 0
        if ones == 5:
            out.append(0)
            ones = 0
    return np.array(out, np.uint8)


def nrzi(bits: Bits) -> Bits:
    """The level changes for a zero and stays for a one."""
    return (np.cumsum(1 - bits.astype(np.int64)) % 2).astype(np.uint8)


def place(out: IQ, start: int, burst: NDArray, ramp: int) -> None:
    """Add a burst with short ramps, so that switching it on does not splash over the band."""
    burst = burst[: max(0, out.size - start)]
    if burst.size > 2 * ramp:
        edge = 0.5 - 0.5 * np.cos(np.pi * np.arange(ramp) / ramp)
        burst = burst.copy()
        burst[:ramp] *= edge
        burst[-ramp:] *= edge[::-1]
        out[start : start + burst.size] += burst


# AIS


def six_bit(text: str, length: int) -> Bits:
    codes = [ord(c) - 64 if c >= "@" else ord(c) for c in text.ljust(length, "@")[:length]]
    return np.concatenate([bits_of(code, 6) for code in codes])


def position_report(rng: np.random.Generator, station: int) -> Bits:
    return np.concatenate(
        [
            *(bits_of(1, 6), bits_of(0, 2), bits_of(station, 30)),
            bits_of(int(rng.integers(0, 9)), 4),
            bits_of(0x80, 8),  # rate of turn: not available
            bits_of(int(rng.integers(0, 300)), 10),
            bits_of(0, 1),
            bits_of(181 * 600_000, 28),  # longitude and latitude: not available
            bits_of(91 * 600_000, 27),
            bits_of(int(rng.integers(0, 3600)), 12),
            bits_of(int(rng.integers(0, 360)), 9),
            bits_of(int(rng.integers(0, 60)), 6),
            bits_of(0, 6),
            random_bits(rng, 19),  # the slot reservation
        ]
    )


def static_data(rng: np.random.Generator, station: int) -> Bits:
    return np.concatenate(
        [
            *(bits_of(5, 6), bits_of(0, 2), bits_of(station, 30), bits_of(0, 2), bits_of(0, 30)),
            six_bit("TEST2", 7),
            six_bit("TEST1", 20),
            bits_of(int(rng.integers(20, 90)), 8),
            random_bits(rng, 30),
            bits_of(1, 4),
            random_bits(rng, 28),
            six_bit("NOWHERE", 20),
            bits_of(0, 2),
        ]
    )


def safety_text(rng: np.random.Generator, station: int) -> Bits:
    head = [bits_of(14, 6), bits_of(0, 2), bits_of(station, 30), bits_of(0, 2)]
    return np.concatenate([*head, six_bit(AIS_TEXT, len(AIS_TEXT))])


def ais(rng: np.random.Generator, seconds: float) -> IQ:
    """Several ships that share the slots of one channel; each is a little off frequency."""
    sps = RATE // 9600
    slot = RATE * 60 / 2250
    out = np.zeros(round(seconds * RATE), np.complex64)
    training = np.tile(np.array([0, 1], np.uint8), 12)
    makers = (position_report, static_data, position_report, safety_text)
    at, sent = int(rng.integers(0, 3)), 0
    while at * slot < out.size:
        message = makers[sent % len(makers)](rng, AIS_STATIONS[int(rng.integers(0, 3))])
        body = frame(np.packbits(message).tobytes())
        bits = nrzi(np.concatenate([random_bits(rng, 8), training, FLAG, body, FLAG, [0, 0]]))
        burst = gfsk(bits, sps, RATE, 2400.0, 0.4)
        turn = np.exp(2j * np.pi * rng.uniform(-300, 300) / RATE * np.arange(burst.size))
        place(out, round(at * slot), burst * turn, 6 * sps)
        at += int(np.ceil(bits.size / 256)) + int(rng.integers(0, 8))
        sent += 1
    return unit(out)


# AX.25


def address(name: str, ssid: int = 0, last: bool = False, command: bool = False) -> bytes:
    head = bytes(ord(c) << 1 for c in name.ljust(6))
    return head + bytes([command << 7 | 0x60 | ssid << 1 | last])


def ax25(to: str, sender: str, control: int, pid: int | None, info: bytes) -> bytes:
    addresses = address(to, command=True) + address(sender, 1, last=True)
    return addresses + bytes([control]) + (b"" if pid is None else bytes([pid])) + info


def plain_frames(rng: np.random.Generator) -> list[bytes]:
    """A connected session: numbered frames, an acknowledgement and a beacon that is not APRS."""
    number = int(rng.integers(0, 8))
    letters = bytes(rng.integers(97, 123, int(rng.integers(20, 60)), dtype=np.uint8))
    return [
        ax25("TEST2", "TEST1", number << 1, 0xF0, b"Hello from TEST1 " + letters),
        ax25("TEST1", "TEST2", number << 5 | 0x01, None, b""),
        ax25("BEACON", "TEST1", 0x03, 0xF0, b"Mailbox TEST1 " + letters),
    ]


def aprs_frames(rng: np.random.Generator) -> list[bytes]:
    values = ",".join(f"{v:03d}" for v in rng.integers(0, 256, 5))
    payloads = [
        b"!0000.00N/00000.00E-TEST1",
        b">TEST1 status text",
        b":TEST2    :hello from TEST1{" + str(int(rng.integers(1, 999))).encode(),
        f"T#{int(rng.integers(0, 999)):03d},{values},00000000".encode(),
    ]
    first = int(rng.integers(0, len(payloads)))
    return [ax25("APZTST", "TEST1", 0x03, 0xF0, payloads[(first + i) % 4]) for i in range(2)]


def transmissions(
    rng: np.random.Generator,
    seconds: float,
    frames: Callable[[np.random.Generator], list[bytes]],
    modulate: Callable[[np.random.Generator, Bits], NDArray],
    head: int,
) -> IQ:
    """Frames in short transmissions, each led in by flags while the transmitter settles."""
    out = np.zeros(round(seconds * RATE), np.complex64)
    at = int(rng.uniform(0.02, 0.08) * RATE)
    while at < out.size:
        parts: list[Sequence[int] | Bits] = [FLAG] * head
        for data in frames(rng):
            parts += [frame(data), FLAG]
        bits = np.concatenate([*parts, FLAG, FLAG]).astype(np.uint8)
        burst = modulate(rng, bits)
        place(out, at, burst, RATE // 1000)
        at += burst.size + int(rng.uniform(0.1, 0.4) * RATE)
    return unit(out)


def bell202(rng: np.random.Generator, bits: Bits) -> NDArray:
    """1200 Hz for a one and 2200 Hz for a zero, after NRZI, as audio on a narrow FM transmitter."""
    sps = RATE // 1200
    tones = np.where(np.repeat(nrzi(bits), sps) > 0, 1200.0, 2200.0)
    audio = np.sin(2 * np.pi * np.cumsum(tones) / RATE + rng.uniform(0, 2 * np.pi))
    if rng.random() < 0.5:  # many radios boost high audio by 6 dB an octave before they transmit
        audio *= tones / 2200.0
    return fm(audio * 3000.0 + rng.uniform(-200, 200), RATE)


def g3ruh(rng: np.random.Generator, bits: Bits) -> NDArray:
    """Scrambled by 1 + x^12 + x^17, shaped to 4800 Hz and put straight on an FM transmitter."""
    sps = RATE // 9600
    register = rng.integers(0, 2, 17).tolist()
    sent = []
    for bit in nrzi(bits).tolist():
        now = bit ^ register[-12] ^ register[-17]
        register = [*register[1:], now]
        sent.append(now)
    train = np.zeros(len(sent) * sps)
    train[::sps] = np.array(sent) * 2.0 - 1.0
    half = rrc_taps(sps, 0.5)
    pulse = np.convolve(half, half)
    pulse /= pulse.max()
    return fm(np.convolve(train, pulse, mode="same") * 3000.0 + rng.uniform(-200, 200), RATE)


def ax25_1200(rng: np.random.Generator, seconds: float) -> IQ:
    return transmissions(rng, seconds, plain_frames, bell202, 12)


def aprs(rng: np.random.Generator, seconds: float) -> IQ:
    return transmissions(rng, seconds, aprs_frames, bell202, 12)


def ax25_9600(rng: np.random.Generator, seconds: float) -> IQ:
    return transmissions(rng, seconds, plain_frames, g3ruh, 40)


STATIONS = ("TEST1", "TEST2")

GENERATORS = (
    Generator(
        type="ais",
        rate_hz=RATE,
        width_hz=10_000,
        band_hz=(161_975_000, 162_025_000),
        make=ais,
        min_seconds=1.0,
        markers=(*STATIONS, "NOWHERE", "SAFETY TEXT", *map(str, AIS_STATIONS)),
    ),
    Generator(
        type="ax25-1200",
        rate_hz=RATE,
        width_hz=10_000,
        band_hz=(144_800_000, 145_000_000),
        make=ax25_1200,
        min_seconds=2.0,
        markers=(*STATIONS, "Mailbox", "BEACON"),
    ),
    Generator(
        type="aprs",
        rate_hz=RATE,
        width_hz=10_000,
        band_hz=(144_390_000, 144_800_000),
        make=aprs,
        min_seconds=2.0,
        markers=(*STATIONS, "status text", "APZTST"),
    ),
    Generator(
        type="ax25-9600",
        rate_hz=RATE,
        width_hz=12_000,
        band_hz=(430_000_000, 438_000_000),
        make=ax25_9600,
        min_seconds=1.0,
        markers=(*STATIONS, "Mailbox", "BEACON"),
    ),
)
