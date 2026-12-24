"""dPMR CCH, ETSI TS 102 658 V2.5.1, clauses 7 and 11."""

from collections.abc import Iterator

import numpy as np

from airsweeper.detectors import fourfsk as radio


def _control(levels: np.ndarray) -> dict | None:
    seq = [1] * 9
    for n in range(72):
        seq.append(seq[n] ^ seq[n + 4])
    bits = radio.bits_of_levels(levels) ^ np.array(seq[:72])
    words = radio.number(bits.reshape(12, 6).T)
    # Require six intact shortened Hamming words as well as the seven-bit check.
    if any(radio._remainder(int(word), 4, 0x13) for word in words):
        return None
    raw = bytes(int(word) >> 4 for word in words)
    value = int.from_bytes(raw)
    if radio._remainder(value, 7, 0x89):
        return None
    return {
        "type": "cch",
        "frame_hex": raw.hex(),
        "fn": value >> 46,
        "id_part": value >> 34 & 4095,
        "communications_mode": value >> 31 & 7,
        "version": value >> 29 & 3,
        "format": value >> 27 & 3,
        "emergency_priority": bool(value >> 26 & 1),
        "reserved": value >> 25 & 1,
        "slow_data": value >> 7 & 0x3FFFF,
    }


def frames(bank: radio.Bank) -> Iterator[tuple[float, dict]]:
    wave = radio.NARROW
    symbols = bank.symbols(wave)
    for hit in symbols.hits(radio.levels_of(radio.DPMR_SYNC), 0.9):
        if abs(hit.centre + bank.centre) > 1500:
            continue
        a = symbols.read(hit, 12, 36)
        b = symbols.read(hit, 204, 36)
        if a is None or b is None:
            continue
        first, second = _control(a), _control(b)
        if not first or not second or first["fn"] not in (0, 2) or second["fn"] != first["fn"] + 1:
            continue
        if any(first[key] != second[key] for key in ("communications_mode", "version", "format")):
            continue
        role = "source" if first["fn"] else "destination"
        value = (first["id_part"] << 12) | second["id_part"]
        for offset, fields in ((12, first), (204, second)):
            fields[role] = value
            fields["parties"] = [{"scheme": "dpmr-radio", "role": role, "value": str(value)}]
            yield (hit.at + offset * wave.sps) / wave.rate, fields
