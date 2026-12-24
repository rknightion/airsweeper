"""Synthetic D-STAR slow-data superframes with a D-PRS sentence and repeated text."""

import numpy as np

from airsweeper.synth import fourfsk as tx
from airsweeper.synth.hdlc import fcs


def channel(*, bad: bool = False, sentence: bytes | None = None) -> np.ndarray:
    body = b"TEST1>TEST2:!0102.50N/00203.25E>\r"
    code = int.from_bytes(fcs(body), "little") ^ int(bad)
    data = sentence or (f"$$CRC{code:04X},".encode() + body)
    gps = [
        bytes([48 + len(data[i : i + 5])]) + data[i : i + 5].ljust(5, b"f")
        for i in range(0, len(data), 5)
    ]
    text = [
        bytes([64 + i]) + chunk for i, chunk in enumerate((b"HELLO", b" FROM", b" TEST", b"     "))
    ]
    bits = tx.dstar_bits(np.random.default_rng(7), 63)
    for index, blocks in enumerate((gps[:10], gps[10:], text) if sentence else (gps, text, text)):
        for j, block in enumerate(blocks):
            pos = 79 + 660 + 96 * (index * 21 + 1 + j * 2) + 72
            coded = tx.low_bit_first(
                bytes(x ^ y for x, y in zip(block, b"\x70\x4f\x93" * 2, strict=True))
            )
            bits[pos : pos + 24] = coded[:24]
            bits[pos + 96 : pos + 120] = coded[24:]
    return tx.one_over(tx.gfsk(bits, 10, tx.RATE, 1200.0, 0.5), 1.7)
