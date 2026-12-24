"""EDACS control channel words, as framed by DSD-FME."""

from collections.abc import Iterator

import numpy as np

from airsweeper.detectors import fourfsk as radio
from airsweeper.detectors import trunking as trunk


def frames(bank: radio.Bank) -> Iterator[tuple[float, dict]]:
    for wave in trunk.EDACS:
        symbols = bank.symbols(wave)
        hits = radio.evenly(
            symbols.hits(trunk._signs(trunk.EDACS_SYNC, 48), 0.8), 288 * wave.sps, wave.sps
        )
        if len(hits) < 3:
            continue
        found = []
        for hit in hits:
            if abs(hit.centre + bank.centre) > 2500:
                continue
            levels = symbols.read(hit, 48, 240)
            if levels is None:
                continue
            copies = np.clip(levels, -1.5, 1.5).reshape(2, 3, 40)
            for index, word in enumerate(
                radio.number(copies[:, 0] - copies[:, 1] + copies[:, 2] > 0)
            ):
                value = int(word)
                if not value or not trunk._edacs_passes(value):
                    continue
                found.append(
                    (
                        (hit.at + (48 + 120 * index) * wave.sps) / wave.rate,
                        {
                            "type": "control-word",
                            "word_index": index,
                            "data": value >> 12,
                            "frame_hex": value.to_bytes(5).hex(),
                            "measurements": [
                                {"name": "symbol_rate", "unit": "Bd", "value": wave.baud}
                            ],
                        },
                    )
                )
        if len(found) >= max(4, len(hits) / 2):
            yield from found
