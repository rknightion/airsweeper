"""Generated dPMR CCH and NXDN FACCH signalling, ETSI TS 102 658 and NXDN TS 1-A."""

import numpy as np

from airsweeper.synth import fourfsk as tx


def _iq(bits: np.ndarray, baud: int) -> np.ndarray:
    sps = 48000 // baud
    taps = tx.spectrum_taps(tx.rrc_sinc(baud), sps, baud)
    return np.pad(tx.four_level(bits, sps, 48000, 350 if baud == 2400 else 800, taps), 800)


def dpmr(*, damage: bool = False) -> np.ndarray:
    parts = []
    for n in range(4):
        parts.append(tx.hex_bits("5FF77D" if n % 2 == 0 else "577577"))
        bits = np.concatenate(
            [tx.bits_of(n, 2), tx.bits_of(10 + n, 12), np.zeros(9, np.uint8), tx.bits_of(7, 18)]
        )
        bits = np.concatenate([bits, tx.bits_of(tx.crc(bits, 9, 7) ^ int(damage), 7)])
        words = [
            tx.bits_of((int(v) << 4) | tx.cyclic(int(v), 8, 4, 0x13), 12) for v in np.packbits(bits)
        ]
        mask = 511
        data = np.stack(words).T.ravel()
        for i in range(len(data)):
            data[i] ^= mask & 1
            mask = (mask >> 1) | (((mask ^ (mask >> 4)) & 1) << 8)
        parts.extend([data, np.zeros(288, np.uint8)])
    return _iq(np.tile(np.concatenate(parts), 3), 2400)


def nxdn(baud: int, *, large: bool = False, damage: bool = False) -> np.ndarray:
    msg = bytes.fromhex("32 00 20 00 15 00 17 00 2a 00")
    if large:
        msg = b"\x01" + msg + bytes(12)
    bits = np.unpackbits(np.frombuffer(msg, np.uint8))
    width, poly = (15, 0x4CC5) if large else (12, 0x80F)
    check = tx.crc(bits, poly, width, (1 << width) - 1) ^ int(damage)
    encoded = tx.convolve(
        np.concatenate([bits, tx.bits_of(check, width), np.zeros(4, np.uint8)]), tx.K5
    )
    if large:
        body = np.delete(encoded.reshape(29, 14), [3, 11], axis=1).T.ravel()
    else:
        part = np.delete(encoded.reshape(48, 4), 1, axis=1).reshape(9, 16).T.ravel()
        body = np.concatenate([np.zeros(60, np.uint8), part, part])
    link = tx.bits_of(0x49 if large else 0x41, 7)
    data = np.concatenate([np.ones(16, np.uint8), body])
    data[:14:2] = link
    data[14] = int(link[:4].sum()) % 2
    reg = 0b011100100
    for i in range(0, len(data), 2):
        data[i] ^= reg & 1
        reg = (reg >> 1) | (((reg ^ (reg >> 4)) & 1) << 8)
    return _iq(np.tile(np.concatenate([tx.hex_bits("CDF59"), data]), 6), baud)
