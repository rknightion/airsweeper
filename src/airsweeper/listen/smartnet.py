"""Motorola SmartNet outbound signalling words, as framed by OP25."""

from collections.abc import Iterator

import numpy as np

from airsweeper.detectors import fourfsk as radio
from airsweeper.detectors import trunking as trunk


def frames(bank: radio.Bank) -> Iterator[tuple[float, dict]]:
    symbols = bank.symbols(trunk.SMARTNET)
    hits = symbols.fold(trunk._signs(0xAC, 8), 84)
    if len(hits) < 6:
        return
    found = []
    for hit in hits:
        levels = symbols.read(hit, 8, 76)
        if levels is None or abs(hit.centre + bank.centre) > 2000:
            continue
        bits = (levels > 0).astype(np.int64)
        if not trunk._smartnet_passes(bits):
            continue
        # Recover the same checked data bits after differential parity correction.
        pairs = bits.reshape(4, 19).T.reshape(-1, 2)
        data = pairs[:, 0].copy()
        wrong = pairs[:, 1] ^ data ^ np.append(0, data[:-1])
        data[:-1] ^= wrong[:-1] & wrong[1:]
        address = int(radio.number(data[:16])) ^ 0x33C7
        group = not bool(data[16])
        found.append(
            (
                hit.at / trunk.SMARTNET.rate,
                {
                    "type": "osw",
                    "address": address,
                    "group": group,
                    "command": int(radio.number(data[17:27])) ^ 0x32A,
                    "frame_hex": np.packbits(data[:37]).tobytes().hex(),
                    "frame_bits": 37,
                    "parties": [
                        {
                            "scheme": "smartnet-group" if group else "smartnet-radio",
                            "role": "address",
                            "value": str(address),
                        }
                    ],
                },
            )
        )
    if len(found) >= max(4, 0.3 * len(hits)):
        yield from found
