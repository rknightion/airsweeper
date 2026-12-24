"""M17 packet mode from specification 2.2."""

import numpy as np

from airsweeper.synth import fourfsk as tx


def packet(text: str, *, damage: bool = False, encrypted: bool = False) -> np.ndarray:
    bits = tx.m17_setup()[:224]
    bits[96:112] = tx.bits_of(2 + 8 * int(encrypted), 16)
    setup = np.concatenate([bits, tx.bits_of(tx.crc(bits, 0x5935, 16, 0xFFFF), 16)])
    parts = [
        np.tile(tx.hex_bits("77"), 48),
        tx.m17_frame("55F7", tx.m17_code(setup, [1, *[1, 0, 1, 1] * 15])),
    ]
    data = b"\x05" + text.encode() + b"\0"
    crc = tx.crc(np.unpackbits(np.frombuffer(data, np.uint8)), 0x5935, 16, 0xFFFF)
    data += (crc ^ int(damage)).to_bytes(2)
    for i in range(0, len(data), 25):
        chunk = data[i : i + 25]
        count = 32 + len(chunk) if i + 25 >= len(data) else i // 25
        body = np.concatenate(
            [np.unpackbits(np.frombuffer(chunk.ljust(25, b"\0"), np.uint8)), tx.bits_of(count, 6)]
        )
        parts.append(tx.m17_frame("75FF", tx.m17_code(body, [1] * 7 + [0])))
    parts.append(np.tile(tx.hex_bits("555D"), 24))
    return tx.four_level(np.concatenate(parts), 10, tx.RATE, 800.0, tx.rrc_taps(10, 0.5, 12))
