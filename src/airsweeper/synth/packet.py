"""Invented TARPN IL2P draft 0.6 and FX.25 revision 01.06 packets."""

from __future__ import annotations

import numpy as np

from airsweeper.synth import hdlc
from airsweeper.synth.base import IQ, Generator, bits_of, fm, gfsk, unit
from airsweeper.synth.reed_solomon import Encoder

RATE = 48000
IL = Encoder(0x11D, 0)
FX = Encoder(0x11D, 1)


def _word(data: bytes, parity: int) -> bytes:
    state = 0x1F0
    out = []
    for bit in np.unpackbits(np.frombuffer(data, np.uint8)).tolist():
        sent = (state ^ bit) & 1
        state = (state >> 1) ^ (sent * 0x108)
        out.append(sent)
    scrambled = np.packbits(out).tobytes()
    return scrambled + IL.parity(scrambled, parity)


def il_frame(info: bytes, *, transparent: bool = False, baseline: bool = False) -> bytes:
    header = bytearray(13)
    raw = hdlc.ax25("TEST2", "TEST1", 3, 240, info)
    if transparent:
        info = raw
    else:
        header[:12] = bytes(ord(c) - 32 for c in "TEST2 TEST1 ")
        header[1] |= 128
        header[12] = 1
        # Unnumbered information, no layer 3, command.
        for index in (0, 1, 2, 3, 4, 9):
            header[index] |= 64
    for i in range(10):
        header[2 + i] |= ((len(info) >> (9 - i)) & 1) << 7
    encoded = _word(bytes(header), 2)
    limit = 247 if baseline else 239
    blocks = (len(info) + limit - 1) // limit
    if blocks:
        small, extra = divmod(len(info), blocks)
        parity = (
            next(p for m, p in ((61, 2), (123, 4), (185, 6), (247, 8)) if small <= m)
            if baseline
            else 16
        )
        for i in range(blocks):
            length = small + int(i < extra)
            encoded += _word(info[:length], parity)
            info = info[length:]
    crc = int.from_bytes(hdlc.fcs(raw), "little")
    for shift in (12, 8, 4, 0):
        nibble = (crc >> shift) & 15
        value = 0
        for i, column in enumerate((0x71, 0x62, 0x54, 0x38)):
            if nibble & (1 << i):
                value ^= column
        encoded += bytes([value])
    return encoded


def fx_frame(info: bytes, *, damage_fcs: bool = False) -> bytes:
    body = hdlc.frame(hdlc.ax25("TEST1", "TEST2", 3, 240, info))
    if damage_fcs:
        body[-3] ^= 1
    framed = np.concatenate([hdlc.FLAG, body, np.tile(hdlc.FLAG, 64)])
    data = np.packbits(framed[:512], bitorder="little").tobytes()
    return data + FX.parity(data.ljust(239, b"\0"), 16)


def generate(rng: np.random.Generator, seconds: float, *, fx: bool) -> IQ:
    out = np.zeros(round(seconds * RATE), np.complex64)
    start = RATE // 20
    while start < out.size:
        data = rng.bytes(24)
        if fx:
            packet = (0xC7DC0508F3D9B09E).to_bytes(8, "little") + fx_frame(data)
            bits = np.unpackbits(np.frombuffer(packet, np.uint8), bitorder="little")
            wave = hdlc.g3ruh(rng, np.concatenate([np.tile(hdlc.FLAG, 16), bits, hdlc.FLAG]))
        else:
            bits = np.unpackbits(np.frombuffer(il_frame(data), np.uint8))
            sent = np.concatenate(
                [np.tile(bits_of(2, 2), 40), bits_of(0xF15E48, 24), bits, hdlc.FLAG]
            )
            wave = gfsk(sent, RATE // 4800, RATE, 2000, 0.5)
        hdlc.place(out, start, wave, 24)
        start += wave.size + int(rng.uniform(0.09, 0.19) * RATE)
    return unit(out)


GENERATORS = (
    Generator(
        "il2p",
        RATE,
        9000,
        (144000000, 146000000),
        lambda rng, s: generate(rng, s, fx=False),
        markers=("TEST1", "TEST2"),
    ),
    Generator(
        "fx25",
        RATE,
        12000,
        (430000000, 438000000),
        lambda rng, s: generate(rng, s, fx=True),
        markers=("TEST1", "TEST2"),
    ),
)


def modem(mode: str, *, damaged: bool = False) -> IQ:
    """One invented frame for tests of the alternative IL2P modems."""
    sync = 0x5D57DF7F if mode == "c4" else 0xF15E48
    prefix = bits_of(sync ^ int(damaged), 32 if mode == "c4" else 24)
    body = np.unpackbits(np.frombuffer(il_frame(b"test packet"), np.uint8))
    bits = np.concatenate([np.tile(bits_of(1, 2), 48), prefix, body, np.tile(bits_of(2, 2), 40)])
    pairs = 2 * bits[::2] + bits[1::2]
    if mode == "c4":
        audio = np.repeat(np.array([1, 3, -1, -3])[pairs], 10) * 650.0
    elif mode == "afsk":
        audio = 1400 * np.sin(
            2 * np.pi / RATE * np.cumsum(np.repeat(np.where(bits, 1200.0, 2200.0), 40))
        )
    elif mode in ("bpsk", "qpsk"):
        turns = (1 - bits) * 2 if mode == "bpsk" else np.array([2, -1, 1, 0])[pairs]
        phase = np.repeat(np.cumsum(turns), 40) * np.pi / 2
        audio = 1500 * np.cos(phase + np.arange(len(phase)) * 2 * np.pi * 1500 / RATE)
    else:
        audio = np.repeat(np.where(bits, 1200.0, -1200.0), RATE // int(mode))
    return fm(audio, RATE)
