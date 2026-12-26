"""NXDN TS 1-A version 2.0, clauses 4.5 and 6.4. FACCH, SACCH and Type D SCCH."""

from collections.abc import Iterator

import numpy as np

from airsweeper.detectors import fourfsk as radio


def _mask() -> np.ndarray:
    seq = [0, 0, 1, 0, 0, 1, 1, 1, 0]
    for n in range(182):
        seq.append(seq[n] ^ seq[n + 4])
    return 1 - 2 * np.array(seq[:182])


def _data(soft: np.ndarray, *, idas: bool = False) -> list[bytes | None]:
    """Run equal-length blocks through the trellis together, keeping one verdict per block."""
    count, length = soft.shape
    if not count:
        return []
    if length == 60:
        columns, pattern = 12, [1, 1, 1, 1, 1, 0]
        width, poly = (7, 9) if idas else (6, 0x27)
    elif length == 144:
        columns, pattern, width, poly = 16, [1, 0, 1, 1], 12, 0x80F
    else:
        columns, pattern, width, poly = 12, [1, 1, 1, 0, 1, 1, 1, 1, 1, 1, 1, 0, 1, 1], 15, 0x4CC5
    ordered = soft.reshape(count, columns, -1).transpose(0, 2, 1).reshape(count, length)
    keep = np.tile(np.array(pattern, bool), length // sum(pattern))
    full = np.zeros((count, len(keep)))
    full[:, keep] = ordered
    decoded = radio.viterbi(full.reshape(count, -1, 2), radio.K5, 4)[:, :-4]
    return [
        _checked(bits, row, keep, width, poly) for bits, row in zip(decoded, ordered, strict=True)
    ]


def _checked(bits, ordered, keep, width, poly) -> bytes | None:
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
    if np.count_nonzero(coded[keep] != (ordered < 0)) > len(ordered) // 40:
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
    if large:
        labels[9] = "data-header"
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
    if op in (1, 9, 0x38):
        fields.update(cipher_type=msg[7] >> 6, key_id=msg[7] & 63)
    if op == 9:
        fields["tx_fragment"] = int.from_bytes(msg[9:11]) & 511
    if op in (9, 0x38):
        fields["encrypted"] = bool(fields["cipher_type"])
        fields.update(
            confirmed=bool(msg[8] & 128),
            selective_retry=bool(msg[8] & 32),
            blocks=msg[8] & 15,
            padding=msg[9] >> 3,
            start_fragment=bool(msg[9] & 4),
            circulate=bool(msg[9] & 2),
        )
    return fields


def _scch(raw: bytes) -> dict | None:
    value = int.from_bytes(raw) >> 7
    index = value >> 23
    area = value >> 22 & 1
    a, b = value >> 17 & 31, value >> 12 & 31
    ident = value >> 1 & 2047
    individual = bool(value & 1)
    fields: dict = {
        "type": "scch",
        "variant": "idas",
        "info": 4 - index,
        "area": area,
        "frame_hex": raw.hex(),
        "frame_bits": 32,
        "repeater_1": a,
        "repeater_2": b,
    }
    if index == 3:
        if individual:
            return None
        fields.update(
            message="call-options",
            call_options=value >> 9 & 7,
            cipher_type=value >> 7 & 3,
            key_id=value >> 1 & 63,
        )
        fields["protected_voice"] = bool(fields["cipher_type"])
        return fields
    if index in (1, 2) and ident == 31:
        return None
    fields.update(identifier=ident, individual=individual)
    if not index and ident in (2041, 2044, 2045, 2046):
        fields["message"] = {2041: "site", 2044: "free", 2045: "halt", 2046: "idle"}[ident]
        if ident == 2041:
            fields.update(
                site_type=a,
                site_code=b,
                parties=[{"role": "site", "scheme": "idas-site", "value": str(b)}],
            )
        return fields
    fields["message"] = ("busy", "source", "target")[index]
    if index == 0 and a == 31:
        fields["message"] = "termination"
    elif index == 0 and a == 0 and individual:
        fields["message"] = "registration"
    group = not individual and index != 1
    fields["parties"] = [
        {
            "role": "sender" if index == 1 else "group" if group else "receiver",
            "scheme": "idas-group" if group else "idas-radio",
            "value": f"{b}-{ident}",
        }
    ]
    return fields


def _slow(segments, wave):
    """A seven-bit SCCH check needs a second checked word on the same frame grid."""
    previous = None
    sent = False
    fragments = []
    for hit, link, word, idas in segments:
        gap = (
            previous is None
            or abs(hit.at - previous[0].at - 192 * wave.sps) > wave.sps
            or (link ^ previous[1]) & 1
            or idas != previous[3]
        )
        if gap:
            sent = False
            fragments = []
        if idas:
            if not gap:
                for h, l, w in [(hit, link, word)] if sent else [previous[:3], (hit, link, word)]:
                    if fields := _scch(w):
                        fields.update(
                            lich=l,
                            outbound=bool(l & 1),
                            measurements=[
                                {"name": "symbol_rate", "value": wave.baud, "unit": "Bd"}
                            ],
                        )
                        yield (h.at + 18 * wave.sps) / wave.rate, fields
                sent = True
        else:
            sequence = word[0] >> 6
            if sequence == 3:
                fragments = []
            if sequence != 3 - len(fragments) or (
                fragments and (fragments[0][1][0] ^ word[0]) & 63
            ):
                fragments = []
            else:
                fragments.append((hit, word))
                if len(fragments) == 4:
                    message = 0
                    for _, part in fragments:
                        message = message << 18 | int.from_bytes(part[1:]) >> 6
                    if message >> 64 & 63 in (1, 0x30, 0x31, 0x32, 0x33) and (
                        fields := _fields(message.to_bytes(9))
                    ):
                        fields.update(
                            variant="sacch",
                            ran=word[0] & 63,
                            lich=link,
                            outbound=bool(link & 1),
                            frame_hex=b"".join(p for _, p in fragments).hex(),
                            frame_bits=128,
                            measurements=[
                                {"name": "symbol_rate", "value": wave.baud, "unit": "Bd"}
                            ],
                        )
                        yield (fragments[0][0].at + 18 * wave.sps) / wave.rate, fields
                    fragments = []
        previous = hit, link, word, idas


def _packets(blocks, wave):
    """Accept only a complete countdown on one channel with a valid packet CRC."""
    header = None
    chunks = []
    for sample, link, raw, fields in blocks:
        if fields:
            header = fields if fields["opcode"] in (9, 0x38) and not fields["encrypted"] else None
            first = sample
            chunks = []
            continue
        if header is None:
            continue
        large = len(raw) == 25
        msg = raw[1:23] if large else raw[:10]
        remaining = header["blocks"] - len(chunks)
        if (
            header["lich"] != link
            or (header["variant"] == "facch2") != large
            or (large and header["ran"] != raw[0] & 63)
            or msg[0] & 63 != (11 if header["opcode"] == 9 else 0x39)
            or msg[1] != remaining * 17
            or sample - first > (len(chunks) + 1) * 193 * wave.sps
        ):
            header = None
            continue
        chunks.append(raw)
        if remaining:
            continue
        body = b"".join(b[3:23] if large else b[2:10] for b in chunks)
        length = len(body) - header["padding"]
        if length >= 4 and header["padding"] < len(msg) - 2:
            crc = 0xFFFFFFFF
            for octet in body[:length]:
                crc ^= octet << 24
                for _ in range(8):
                    crc = ((crc << 1) & 0xFFFFFFFF) ^ (0x04C11DB7 if crc >> 31 else 0)
            if crc == 0:
                yield (
                    first / wave.rate,
                    dict(
                        header,
                        type="data-packet",
                        data_hex=body[: length - 4].hex(),
                        frame_hex=header["frame_hex"] + b"".join(chunks).hex(),
                        frame_bits=header["frame_bits"] * (len(chunks) + 1),
                    ),
                )
        header = None


def frames(bank: radio.Bank) -> Iterator[tuple[float, dict]]:
    for wave in (radio.NARROW, radio.NXDN_WIDE):
        symbols = bank.symbols(wave)
        candidates = []
        for hit in symbols.hits(radio.levels_of(radio.NXDN_SYNC), 0.92):
            levels = symbols.read(hit, 10, 182)
            if levels is None or not bank.on_channel(hit, 2000):
                continue
            levels = levels * _mask()
            if min(abs(levels[:8])) < 1.6:
                continue
            bits = (levels[:8] < 0).astype(np.int64)
            if bits[:4].sum() % 2 != bits[7]:
                continue
            link = int(radio.number(bits[:7]))
            soft = radio.soft_bits(levels[8:])
            idas = link in (
                0x60,
                0x61,
                0x62,
                0x63,
                0x68,
                0x69,
                0x6E,
                0x6F,
                0x70,
                0x71,
                0x72,
                0x73,
                0x75,
                0x76,
                0x77,
            )
            candidates.append((hit, link, idas, soft))
        if not candidates:
            continue

        # Extra carriers must not multiply the number of trellis walks per sync.
        soft = np.stack([row[3] for row in candidates])
        whole = _data(soft)
        halves = _data(soft[:, 60:].reshape(-1, 144))
        segments = []
        blocks = []
        for is_idas in (False, True):
            indices = [
                i
                for i, (_, link, idas, _) in enumerate(candidates)
                if idas == is_idas and (idas or 0x30 <= link <= 0x37 or 0x50 <= link <= 0x57)
            ]
            words = _data(soft[indices, :60], idas=is_idas)
            for i, word in zip(indices, words, strict=True):
                if word is not None:
                    hit, link, _, _ = candidates[i]
                    segments.append((hit, link, word, is_idas))
        segments.sort(key=lambda item: item[0].at)
        for i, (hit, link, _, _) in enumerate(candidates):
            for offset, raw in ((0, whole[i]), (60, halves[2 * i]), (204, halves[2 * i + 1])):
                if raw is None:
                    continue
                sample = hit.at + (18 + offset // 2) * wave.sps
                fields = _fields(raw)
                blocks.append((sample, link, raw, fields))
                if fields is None:
                    continue
                fields.update(
                    lich=link,
                    rf_channel=link >> 5,
                    function=link >> 3 & 3,
                    option_bits=link >> 1 & 3,
                    outbound=bool(link & 1),
                    measurements=[{"name": "symbol_rate", "value": wave.baud, "unit": "Bd"}],
                )
                yield sample / wave.rate, fields
        yield from _packets(blocks, wave)
        yield from _slow(segments, wave)
