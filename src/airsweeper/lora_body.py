"""Explicit LoRa payloads per Xu et al., From Demodulation to Decoding.

Public fields follow Meshtastic RadioInterface.h and LoRaWAN TS001 section 4.
A PHY check says nothing about the application or its authentication.
"""

import re
from binascii import crc_hqx

import numpy as np
from scipy import fft

from airsweeper.detectors import lora


def _block(lines, rows, reduced):
    values = lines // 4 if reduced else (lines - 1) % (1 << rows)
    gray = values ^ (values >> 1)
    for i in range(rows):
        word = sum(((int(v) >> ((i - j) % rows)) & 1) << j for j, v in enumerate(gray))
        # The 4/7 and 4/8 codes can correct a single error. The shorter
        # codes offer detection only. Leave those data bits for the CRC.
        if len(lines) >= 7:
            masks = (0x17, 0x2E, 0x4B, 0x8D)[: len(lines) - 4]
            syndrome = sum(((word & m).bit_count() & 1) << k for k, m in enumerate(masks))
            columns = (13, 7, 11, 14) if len(lines) == 8 else (5, 7, 3, 6)
            if syndrome in columns:
                word ^= 1 << columns.index(syndrome)
        yield word & 15


def payload(chips, hit):
    if hit.clock is None or hit.header is None:
        return None
    length, cr, has_crc = hit.header
    if not has_crc or length < 2:
        return None
    sf = hit.factor
    size = 1 << sf
    slow = size / hit.bandwidth_hz > 0.016
    rows = sf - 2 * slow
    first = sf - 2 if sf >= 7 else sf
    nibbles = 2 * (length + 2)
    blocks = (5 + nibbles - first + rows - 1) // rows
    begin, carrier, frac, half = hit.clock
    count = 8 + blocks * (cr + 4)
    begin = 2 * begin + int(half) - (carrier % 2)
    end = begin + 2 * size * count
    if end > len(chips):
        return None
    data = chips[begin:end:2]
    bins = np.arange(size)
    ref = np.exp(
        -1j * np.pi * (bins * bins / size - bins + 2 * (frac + carrier // 2) * bins / size)
    ).astype("c8")
    tones = fft.fft(data.reshape(count, size) * ref, axis=1)
    lines = np.argmax(abs(tones), axis=1)
    words = list(_block(lines[:8], first, sf >= 7))[5:]
    for block in lines[8:].reshape(blocks, 4 + cr):
        words.extend(_block(block, rows, slow))
    raw = bytearray(words[i] + 16 * words[i + 1] for i in range(0, nibbles, 2))
    state = 255
    for i in range(length):
        raw[i] ^= state
        state = ((state << 1) & 255) | ((state & 0xB8).bit_count() & 1)
    check = crc_hqx(raw[:-4], 0) ^ int.from_bytes(raw[-4:-2], "big")
    if check != int.from_bytes(raw[-2:], "little"):
        return None
    return bytes(raw[:-2])


def public(data, sync):
    """Only parse open headers. Never interpret protected application bytes."""
    # LoRa APRS uses the three-byte marker followed by a TNC2 text frame.
    if sync in (None, 0x12):
        match = re.fullmatch(
            rb"<\xff\x01([A-Z0-9-]{1,9})>([A-Z0-9-]{1,9})(?:,[ -~]+)?:[ -~]+", data
        )
        if match:
            return {
                "network": "lora-aprs",
                "body_hex": data.hex(),
                "text": data[3:].decode("ascii"),
                "parties": [
                    {"scheme": "aprs", "value": v.decode("ascii"), "role": r}
                    for v, r in zip(match.groups(), ("sender", "receiver"), strict=True)
                ],
            }
    if sync == lora.MESHTASTIC_SYNC and len(data) >= 16:
        dest = int.from_bytes(data[:4], "little")
        source = int.from_bytes(data[4:8], "little")
        flags = data[12]
        return {
            "network": "meshtastic",
            "source": source,
            "destination": dest,
            "packet_id": int.from_bytes(data[8:12], "little"),
            "hop_limit": flags & 7,
            "want_ack": bool(flags & 8),
            "via_mqtt": bool(flags & 16),
            "hop_start": flags >> 5,
            "channel_hash": data[13],
            "next_hop": data[14],
            "relay": data[15],
            "parties": [
                {"scheme": "meshtastic", "value": str(v), "role": r}
                for r, v in [("sender", source), ("receiver", dest)]
            ],
        }
    if sync == lora.LORAWAN_SYNC and len(data) >= 12 and not data[0] & 31:
        kind = data[0] >> 5
        port = 8 + (data[5] & 15)
        if kind not in (2, 3, 4, 5) or port > len(data) - 4:
            return {}
        address = int.from_bytes(data[1:5], "little")
        up = kind in (2, 4)
        item = {
            "network": "lorawan",
            "direction": "uplink" if up else "downlink",
            "device_address": address,
            "confirmed": kind >= 4,
            "control": data[5],
            "counter_low16": int.from_bytes(data[6:8], "little"),
            "options_bytes": data[5] & 15,
            "mic_checked": False,
            "parties": [
                {"scheme": "lorawan", "value": str(address), "role": "sender" if up else "receiver"}
            ],
        }
        if port < len(data) - 4:
            item["port"] = data[port]
        return item
    return {}
