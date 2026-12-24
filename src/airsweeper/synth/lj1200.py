"""Invented LJ1200 tower words modulated as continuous-phase audio FSK on FM."""

import numpy as np


def tower(rows, baud=1200, rate=48000):
    bits = np.unpackbits(np.frombuffer(b"\x55" * 16 + b"".join(rows), dtype="u1"))
    symbols = (np.arange(int(len(bits) * rate / baud)) * baud / rate).astype(int)
    tone = np.where(bits[symbols], baud, 1.5 * baud)
    audio = np.sin(np.cumsum(tone) * (2 * np.pi / rate))
    iq = np.exp(2j * np.pi * np.cumsum(audio) * 2200 / rate)
    return np.pad(iq, rate // 8).astype("c8")
