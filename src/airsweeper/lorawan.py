"""LoRaWAN 1.1 sections 4 and 6.2. Public fields of PHY-checked frames only."""


def public(data: bytes) -> dict:
    if len(data) < 12 or data[0] & 31:
        return {}
    kind = data[0] >> 5
    if kind in (0, 6):
        return _join(data, kind)
    if kind not in (2, 3, 4, 5):
        return {}
    port = 8 + (data[5] & 15)
    end = len(data) - 4
    if port > end or port == end - 1 or (8 < port < end and data[port] == 0):
        return {}
    address = int.from_bytes(data[1:5], "little")
    up = kind in (2, 4)
    item = {
        "network": "lorawan",
        "direction": "uplink" if up else "downlink",
        "device_address": address,
        "header_hex": data[:8].hex(),
        "confirmed": kind >= 4,
        "control": data[5],
        "adr": bool(data[5] & 128),
        "ack": bool(data[5] & 32),
        "adr_ack_request" if up else "rfu": bool(data[5] & 64),
        "class_b" if up else "frame_pending": bool(data[5] & 16),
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


def _join(data, kind):
    # Exclude the MIC. A join-accept has no clear addressing and is not parsed.
    subtype = data[1] if kind == 6 else None
    if subtype not in (None, 0, 1, 2):
        return {}
    eui = subtype in (None, 1)
    start = 1 if subtype is None else 2
    if len(data) != start + (8 if eui else 3) + 8 + 2 + 4:
        return {}
    device = data[-14:-6][::-1].hex()
    network = data[start:-14][::-1].hex()
    count = int.from_bytes(data[-6:-4], "little")
    item = {
        "network": "lorawan",
        "direction": "uplink",
        "message_type": "join-request" if subtype is None else "rejoin-request",
        "device_eui": device,
        "header_hex": data[:-4].hex(),
        "join_eui" if eui else "network_id": network,
        "mic_checked": False,
        "parties": [
            {"scheme": "eui64", "value": device, "role": "sender"},
            {
                "scheme": "eui64" if eui else "lorawan-netid",
                "value": network,
                "role": "join-server" if eui else "network",
            },
        ],
    }
    if subtype is None:
        item["device_nonce"] = count
    else:
        item.update(rejoin_type=subtype, rejoin_counter=count)
    return item
