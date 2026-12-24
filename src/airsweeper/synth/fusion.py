"""Generated System Fusion frames, Yaesu digital specifications 1.02 section 4."""

import numpy as np

from airsweeper.synth import fourfsk as tx


def _block(data: bytes, damage: bool) -> np.ndarray:
    pn = tx.hex_bits("93D751219C2F6CD0EF0FF83DF1732094ED1E7CD8")
    bits = np.unpackbits(np.frombuffer(data, np.uint8)) ^ pn[: 8 * len(data)]
    crc = tx.crc(bits, 0x1021, 16) ^ 0xFFFF ^ int(damage)
    coded = tx.convolve(np.concatenate([bits, tx.bits_of(crc, 16), np.zeros(4, np.uint8)]), tx.K5)
    return coded.reshape(20, -1, 2).transpose(1, 0, 2).ravel()


def frame(
    number: int,
    data: bytes,
    *,
    mode: int = 2,
    kind: int = 1,
    damage: bool = False,
    last: int = 7,
    block: int = 0,
    final: int = 0,
) -> np.ndarray:
    header = tx.fich(
        number, kind=kind, mode=mode, last=1 if mode == 3 else last, block=block, final=final
    )
    body = np.zeros((5, 144), np.uint8)
    if kind != 1 or mode == 1:
        body[:, :72] = _block(data[:20], damage).reshape(5, 72)
        body[:, 72:] = _block(data[20:], False).reshape(5, 72)
    elif mode == 3:
        body.ravel()[:360] = _block(data, damage)
    else:
        body[:, : 40 if mode == 2 else 72] = _block(data, damage).reshape(5, -1)
    return np.concatenate([tx.hex_bits("D471C9634D"), header, body.ravel()])


def channel(*frames: np.ndarray) -> np.ndarray:
    return np.pad(
        tx.four_level(np.concatenate(frames), 10, tx.RATE, 900.0, tx.rrc_taps(10, 0.2, 12)), 600
    )
