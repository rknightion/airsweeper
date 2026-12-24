"""EDACS control channel words, as framed by DSD-FME."""

from collections.abc import Iterator

import numpy as np

from airsweeper.detectors import fourfsk as radio
from airsweeper.detectors import trunking as trunk


def _standard(first: int, second: int) -> dict:
    """EDACS standard addressing (TSB-69.3). Extended addressing has a different layout."""
    kind = first >> 25
    info: dict = {"variant": "standard", "message_type": kind}
    if kind <= 3:
        info.update(
            grant="voice-group",
            digital=bool(kind & 2),
            emergency=bool(kind & 1),
            channel=first >> 12 & 31,
            transmission_trunking=bool(first & 2048),
            talkgroup=first & 2047,
            source=((first >> 18 & 127) << 7) | (second >> 17 & 127),
        )
    elif kind == 5:
        info.update(
            grant="data",
            individual_call=bool(first >> 24 & 1),
            from_radio=bool(first >> 23 & 1),
            port=((first >> 20 & 7) << 3) | (second >> 20 & 7),
            channel=first >> 15 & 31,
        )
        info["destination" if first & 16384 else "talkgroup"] = first & (
            16383 if first & 16384 else 2047
        )
    elif kind == 7 and first >> 22 & 7 == 3:
        info.update(
            grant="voice-update",
            digital=bool(first >> 20 & 1),
            transmission_trunking=bool(first >> 21 & 1),
            channel=first >> 15 & 31,
        )
        if first & 16384:
            info.update(destination=first & 16383, source=second & 16383)
        else:
            info.update(talkgroup=first & 2047, emergency=bool(first & 8192))
    else:
        return {}
    info["parties"] = [
        {"role": role, "scheme": scheme, "value": str(info[k])}
        for k, role, scheme in (
            ("source", "sender", "edacs-radio"),
            ("destination", "receiver", "edacs-radio"),
            ("talkgroup", "group", "edacs-group"),
        )
        if k in info
    ]
    return info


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
            words = [int(n) for n in radio.number(copies[:, 0] - copies[:, 1] + copies[:, 2] > 0)]
            valid = [bool(w) and trunk._edacs_passes(w) for w in words]
            for index, value in enumerate(words):
                if not valid[index]:
                    continue
                details = {}
                if index == 0 and all(valid):
                    details = _standard(words[0] >> 12, words[1] >> 12)
                    if details:
                        details["second_word_hex"] = words[1].to_bytes(5).hex()
                found.append(
                    (
                        (hit.at + (48 + 120 * index) * wave.sps) / wave.rate,
                        {
                            **details,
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
