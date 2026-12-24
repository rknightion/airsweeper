"""Invented DMR data bursts using TS 102 361-1 tables B.7 to B.10B and B.21."""

import numpy as np

from airsweeper.synth.base import bits_of, crc
from airsweeper.synth.fourfsk import (
    BS_DATA,
    COLOUR,
    DATA_IDLE,
    IDLE,
    dmr_data,
    dmr_downlink,
    dmr_iq,
    golay24,
)


def _air(kind, data):
    bits = np.unpackbits(np.frombuffer(data, np.uint8))
    if kind == 7:
        return dmr_data(7, bits, BS_DATA)
    if kind == 8:
        table = (
            (0, 8, 4, 12, 2, 10, 6, 14),
            (4, 12, 2, 10, 6, 14, 0, 8),
            (1, 9, 5, 13, 3, 11, 7, 15),
            (5, 13, 3, 11, 7, 15, 1, 9),
            (3, 11, 7, 15, 1, 9, 5, 13),
            (7, 15, 1, 9, 5, 13, 3, 11),
            (2, 10, 6, 14, 0, 8, 4, 12),
            (6, 14, 0, 8, 4, 12, 2, 10),
        )
        constellation = (2, 10, 7, 15, 14, 6, 11, 3, 13, 5, 8, 0, 1, 9, 4, 12)
        points = []
        state = 0
        for value in [*(bits.reshape(-1, 3) @ [4, 2, 1]), 0]:
            points.append(constellation[table[state][value]])
            state = value
        encoded = np.concatenate([bits_of(v, 4) for v in points])
        blocks = encoded.reshape(-1, 4)
        bits = np.concatenate([blocks[i::4] for i in range(4)]).ravel()
    else:
        bits = np.r_[bits[:96], np.zeros(4, np.uint8), bits[96:]]
    slot = bits_of(golay24(COLOUR << 4 | kind), 20)
    return np.r_[bits[:98], slot[:10], BS_DATA, slot[10:], bits[98:]]


def packet(rng, kind=7, *, confirmed=False, damage="", udt=False, protected=False, service=None):
    size = {7: 12, 8: 18, 10: 24}[kind] - 2 * confirmed
    if udt:
        values = (int(protected), 1, 0, 1, 4, 1, 2, 3, 4, 5, 6, 7, 8, 1)
        widths = (1, 1, 1, 1, 7, 7, 6, 14, 8, 6, 14, 5, 6, 3)
        data = np.packbits(
            np.concatenate([bits_of(v, n) for v, n in zip(values, widths, strict=True)])
        ).tobytes()
        check = crc(np.unpackbits(np.frombuffer(data, np.uint8)), 0x1021, 16) ^ 0xFFFF
        body = data + check.to_bytes(2)
        header = bytes([0, 5, 0, 0, 2, 0, 0, 1, 0, 0])
    else:
        text = b"synthetic message"
        if service:
            port, payload, compressed = service
            if compressed:
                text = bytes([0, 1, 0, 1, 1]) + payload
            else:
                import struct

                udp = struct.pack(">HHHH", port, port, len(payload) + 8, 0) + payload
                text = struct.pack(">BBHHHBBHII", 69, 0, len(udp) + 20, 1, 0, 64, 17, 0, 1, 2) + udp
        count = (len(text) + 4 + size - 1) // size
        pad = count * size - len(text) - 4
        header = bytes([13 + 64 * confirmed, 160 + count, 0, 0, 2, 0, 0, 1, 18 * 4 + 1, pad * 8])
        if service:
            header = bytes(
                [
                    2 + confirmed + (pad & 16),
                    ((3 if service[2] else 4) << 4) | (pad & 15),
                    0,
                    0,
                    2,
                    0,
                    0,
                    1,
                    128 + count,
                    8,
                ]
            )
        data = text + bytes(pad)
        swapped = np.frombuffer(data, np.uint8).reshape(-1, 2)[:, ::-1]
        body = data + crc(np.unpackbits(swapped), 0x04C11DB7, 32).to_bytes(4, "little")
    h = np.unpackbits(np.frombuffer(header, np.uint8))
    parity = crc(h, 0x1021, 16) ^ 0xFFFF ^ 0xCCCC
    slots = [dmr_data(6, np.r_[h, bits_of(parity, 16)], BS_DATA)]
    if damage == "message":
        body = body[:-1] + bytes([body[-1] ^ 1])
    for i in range(len(body) // size):
        data = body[i * size : (i + 1) * size]
        if confirmed:
            b = np.r_[np.unpackbits(np.frombuffer(data, np.uint8)), bits_of(i, 7)]
            parity = crc(b, 0x59, 9) ^ 511 ^ {7: 240, 8: 511, 10: 271}[kind]
            data = (i * 512 + parity ^ (damage == "block")).to_bytes(2) + data
        slots.append(_air(kind, data))
    idle = dmr_data(DATA_IDLE, IDLE, BS_DATA)
    return dmr_iq(dmr_downlink(rng, [idle, *slots, idle], [idle] * (len(slots) + 2)))


def signalling(rng, controls):
    """Transmit invented control words with an independent CRC on each burst."""
    slots = []
    for kind, raw in controls:
        b = np.unpackbits(np.frombuffer(raw, np.uint8))
        check = (
            crc(b, 0x1021, 16)
            ^ 65535
            ^ {0: 0x6969, 3: 0xA5A5, 4: 0xAAAA, 5: 0, 6: 0xCCCC, 11: 0x3333}[kind]
        )
        slots.append(dmr_data(kind, np.r_[b, bits_of(check, 16)], BS_DATA))
    idle = dmr_data(DATA_IDLE, IDLE, BS_DATA)
    return dmr_iq(dmr_downlink(rng, [idle, *slots, idle], [idle] * (len(slots) + 2)))


def signalling_call(rng, *, private=False, broken=False):
    """A voice header, two alias superframes and a GPS superframe."""
    from airsweeper.synth import fourfsk as f

    slots = [f.dmr_header(f.LC_HEADER, BS_DATA, 64 if private else 0)]
    for index, raw in enumerate(
        (
            bytes([4, 0, 128 + 2 * 10]) + b"sample",
            bytes([5, 0]) + b"call" + bytes(3),
            bytes([8, 0, 0, 128, 0, 0, 192, 0, 0]),
        )
    ):
        if broken and index == 2:
            slots.extend(f.dmr_superframe(rng, f.BS_VOICE))
        bits = np.unpackbits(np.frombuffer(raw, np.uint8))
        checksum = bits_of((sum(raw) + (broken and index == 1)) % 31, 5)
        rows = []
        for i in range(7):
            row = (
                bits[i * 11 : i * 11 + 11]
                if i < 2
                else np.r_[bits[i * 10 + 2 : i * 10 + 12], checksum[i - 2]]
            )
            rows.append(f.by_rows(row, f.HAMMING_16_11, 5))
        rows.append(np.bitwise_xor.reduce(rows, axis=0))
        bursts = f.dmr_superframe(rng, f.BS_VOICE)
        for burst, part in zip(bursts[1:5], np.stack(rows).T.reshape(4, 32), strict=True):
            burst[116:148] = part
        slots.extend(bursts)
    idle = dmr_data(DATA_IDLE, IDLE, BS_DATA)
    return dmr_iq(dmr_downlink(rng, [idle, *slots, idle], [idle] * (len(slots) + 2)))


def short_control(rng, word, *, damage=""):
    """Encode a 28-bit system message across four CACH intervals."""
    from airsweeper.synth.fourfsk import by_rows

    data = bits_of(word, 28)
    message = np.r_[data, bits_of(crc(data, 7, 8) ^ (damage == "crc"), 8)]
    rows = [np.r_[v, bits_of(crc(v, 5, 5), 5)] for v in message.reshape(3, 12)]
    rows.append(np.bitwise_xor.reduce(rows, axis=0))
    rows[3][0] ^= damage == "parity"
    idle = dmr_data(DATA_IDLE, IDLE, BS_DATA)
    bursts = dmr_downlink(rng, [idle] * 4, [idle] * 4).reshape(-1, 288)
    for index, (part, fragment) in enumerate(
        zip(np.stack(rows).T.reshape(4, 17), (1, 3, 3, 2), strict=True), 2
    ):
        tact = by_rows(bits_of(8 | ((index & 1) << 2) | fragment, 4), (5, 7, 6, 3), 3)
        if damage == "tact" and index == 4:
            tact[5] ^= 1
        common = bursts[index, :24]
        common[[0, 4, 8, 12, 14, 18, 22]] = tact
        common[[1, 2, 3, 5, 6, 7, 9, 10, 11, 13, 15, 16, 17, 19, 20, 21, 23]] = part
    return dmr_iq(bursts.ravel())


def vendor_control(rng, payload, *, terminator=False):
    from airsweeper.synth.fourfsk import reed_solomon

    encoded = reed_solomon(list(payload), 3, 8, 0x11D)
    encoded[9:] = [b ^ (0x99 if terminator else 0x96) for b in encoded[9:]]
    frame = dmr_data(2 if terminator else 1, np.unpackbits(np.array(encoded, dtype="u1")), BS_DATA)
    idle = dmr_data(DATA_IDLE, IDLE, BS_DATA)
    return dmr_iq(dmr_downlink(rng, [idle, frame, idle], [idle] * 3))
