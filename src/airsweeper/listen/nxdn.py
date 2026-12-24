"""NXDN TS 1-A version 2.0, clauses 4.5 and 6.4. Clear FACCH signalling."""

from collections.abc import Iterator

import numpy as np

from airsweeper.detectors import fourfsk as radio


def _mask() -> np.ndarray:
    seq = [0, 0, 1, 0, 0, 1, 1, 1, 0]
    for n in range(182):
        seq.append(seq[n] ^ seq[n + 4])
    return 1 - 2 * np.array(seq[:182])


def _data(soft: np.ndarray) -> bytes | None:
    if len(soft) == 144:
        columns, pattern, width, poly = 16, [1, 0, 1, 1], 12, 0x80F
    else:
        columns, pattern, width, poly = 12, [1, 1, 1, 0, 1, 1, 1, 1, 1, 1, 1, 0, 1, 1], 15, 0x4CC5
    ordered = soft.reshape(columns, -1).T.ravel()
    keep = np.tile(np.array(pattern, bool), len(soft) // sum(pattern))
    full = np.zeros(len(keep))
    full[keep] = ordered
    bits = radio.viterbi(full.reshape(1, -1, 2), radio.K5, 4)[0, :-4]
    crc = (1 << width) - 1
    for bit in bits.tolist():
        feedback = bit ^ (crc >> (width - 1))
        crc = ((crc << 1) & ((1 << width) - 1)) ^ (feedback * poly)
    if crc:
        return None
    # Cap changes to the transmitted bits. The voice and data channels share slots.
    pad = np.pad(bits, (4, 4))
    coded = np.column_stack(
        (pad[4:] ^ pad[1:-3] ^ pad[:-4], pad[4:] ^ pad[3:-1] ^ pad[2:-2] ^ pad[:-4])
    ).ravel()
    if np.count_nonzero(coded[keep] != (ordered < 0)) > len(soft) // 40:
        return None
    return np.packbits(bits).tobytes()


def _fields(raw: bytes) -> dict | None:
    large = len(raw) == 25
    msg = raw[1:23] if large else raw[:10]
    op = msg[0] & 63
    labels = {
        1: "voice-call",
        0x30: "status-inquiry",
        0x31: "status-answer",
        0x32: "status",
        0x33: "status-response",
        0x38: "short-data-header",
    }
    if op not in labels:
        return None
    source = int.from_bytes(msg[3:5])
    target = int.from_bytes(msg[5:7])
    kind = msg[2] >> 5
    fields: dict = {
        "type": labels[op],
        "opcode": op,
        "flags": msg[0] >> 6,
        "cc_option": msg[1],
        "call_type": kind,
        "option": msg[2] & 31,
        "source": source,
        "destination": target,
        "frame_hex": raw.hex(),
        "frame_bits": 199 if large else 92,
        "variant": "facch2" if large else "facch1",
        "parties": [
            {"scheme": "nxdn-radio", "role": "sender", "value": str(source)},
            {
                "scheme": "nxdn-group" if kind == 1 else "nxdn-radio",
                "role": "receiver",
                "value": str(target),
            },
        ],
    }
    if large:
        fields.update(ran=raw[0] & 63, structure=raw[0] >> 6)
    if op in (0x31, 0x32):
        fields["status"] = msg[8]
    if op in (0x31, 0x33):
        fields["cause"] = msg[7]
    if op in (1, 0x38):
        fields.update(cipher_type=msg[7] >> 6, key_id=msg[7] & 63)
    if op == 0x38:
        fields.update(
            confirmed=bool(msg[8] & 128),
            selective_retry=bool(msg[8] & 32),
            blocks=msg[8] & 15,
            padding=msg[9] >> 3,
            start_fragment=bool(msg[9] & 4),
            circulate=bool(msg[9] & 2),
        )
    return fields


def frames(bank: radio.Bank) -> Iterator[tuple[float, dict]]:
    for wave in (radio.NARROW, radio.NXDN_WIDE):
        symbols = bank.symbols(wave)
        for hit in symbols.hits(radio.levels_of(radio.NXDN_SYNC), 0.92):
            levels = symbols.read(hit, 10, 182)
            if levels is None or abs(bank.centre + hit.centre) > 2000:
                continue
            levels = levels * _mask()
            if min(abs(levels[:8])) < 1.6:
                continue
            bits = (levels[:8] < 0).astype(np.int64)
            if bits[:4].sum() % 2 != bits[7]:
                continue
            link = int(radio.number(bits[:7]))
            soft = radio.soft_bits(levels[8:])
            for offset, block in ((0, soft), (60, soft[60:204]), (204, soft[204:])):
                raw = _data(block)
                if raw is None or (fields := _fields(raw)) is None:
                    continue
                fields.update(
                    lich=link,
                    rf_channel=link >> 5,
                    function=link >> 3 & 3,
                    option_bits=link >> 1 & 3,
                    outbound=bool(link & 1),
                    measurements=[{"name": "symbol_rate", "value": wave.baud, "unit": "Bd"}],
                )
                yield (hit.at + (18 + offset // 2) * wave.sps) / wave.rate, fields
