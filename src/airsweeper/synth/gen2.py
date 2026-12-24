"""Synthetic Gen2 reader Query for a passive envelope test. See GS1 Gen2 v2, clause 6."""

import numpy as np
from scipy.signal import hilbert, resample_poly


def query(tari_us: float, modulation: str, *, damaged: bool = False):
    # Generate at 8 MS/s before modelling the receiver filter.
    data = "10000000000000000"
    word = (9 << 17) ^ (int(data, 2) << 5)
    while word >= 32:
        word ^= 0b101001 << (word.bit_length() - 6)
    bits = data + f"{word ^ int(damaged):05b}"
    tari = round(8 * tari_us)
    one = round(1.75 * tari)
    width = round(0.4 * tari)
    levels = [1.0] * 800 + [0.0] * 100
    sign = 1
    for n in [tari, tari + one, 4 * tari] + [one if bit == "1" else tari for bit in bits]:
        if modulation == "PR-ASK":
            sign = -sign
        levels.extend([float(sign)] * (n - width) + [0.0] * width)
    x = np.array(levels + [1.0] * 800)
    if modulation == "SSB":
        x = hilbert(x)
    return resample_poly(x, 1, 4).astype(np.complex64)
