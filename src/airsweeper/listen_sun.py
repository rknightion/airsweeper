"""IEEE 802.15.4-2015 sections 7.2 and 9, after the SUN-FSK FCS passes.

Wi-SUN header IE and UTT fields follow Wireshark packet-wisun.c.
Only addressing, auxiliary security and header elements are visible here.
"""


def header(psdu: bytes) -> dict:
    """Omit unsupported and incomplete headers. Never return the payload."""
    try:
        return _read(psdu[:-2])
    except ValueError:
        return {}


def _read(data):
    pos = 0
    end = len(data)

    def take(count):
        nonlocal pos
        pos += count
        if pos > end:
            raise ValueError
        return data[pos - count : pos]

    def number(count):
        return int.from_bytes(take(count), "little")

    control = number(2)
    kind = control & 7
    version = control >> 12 & 3
    dst, src = control >> 10 & 3, control >> 14
    compressed = bool(control & 64)
    if kind > 3 or version == 3 or control & 128 or 1 in (dst, src):
        return {}
    if version < 2 and (control & 0x300 or (compressed and not (dst and src))):
        return {}
    if kind == 2 and version < 2 and (control & ~0x3012 or end != 3):
        return {}
    mac = {
        "frame_control": control,
        "frame_type": ("beacon", "data", "ack", "command")[kind],
        "version": version,
        "pending": bool(control & 16),
        "ack_requested": bool(control & 32),
        "pan_compressed": compressed,
    }
    if not control & 256:
        mac["sequence"] = number(1)
    # Table 7-2. With two extended addresses at version 2 there is at most one PAN.
    dest_pan, source_pan = bool(dst), bool(src and not compressed)
    if version == 2:
        if not dst and not src:
            dest_pan = compressed
        elif not src or dst == src == 3:
            dest_pan, source_pan = not compressed, False
    parties = []
    for key, role, mode, pan in (
        ("destination", "receiver", dst, dest_pan),
        ("source", "sender", src, source_pan),
    ):
        if pan:
            mac[key + "_pan"] = take(2)[::-1].hex()
        if mode:
            address = take(2 if mode == 2 else 8)[::-1].hex()
            mac[key] = address
            network = mac.get(key + "_pan", mac.get("destination_pan"))
            # A short address is meaningful only inside its PAN.
            if mode == 3 or network:
                parties.append(
                    {
                        "scheme": "eui64" if mode == 3 else "802.15.4-short",
                        "role": role,
                        "value": address if mode == 3 else f"{network}/{address}",
                    }
                )
    if control & 8:
        if version == 0:
            return {}
        security = number(1)
        if security & (0x80 if version == 2 else 0xE0):
            return {}
        level = security & 7
        end -= (0, 4, 8, 16)[level & 3]
        if pos > end:
            return {}
        mac.update(security_control=security, security_level=level)
        if not security & 32:
            mac["frame_counter"] = number(4)
        key_mode = security >> 3 & 3
        if key_mode > 1:
            mac["key_source"] = take(4 if key_mode == 2 else 8).hex()
        if key_mode:
            mac["key_index"] = number(1)
    result = {"mac": mac, "parties": parties}
    if control & 512:
        elements = []
        while pos < end:
            descriptor = number(2)
            if descriptor & 0x8000:
                return {}
            tag, length = descriptor >> 7, descriptor & 127
            content = take(length)
            if tag in (126, 127):
                if length:
                    return {}
                break
            elements.append(tag)
            if tag == 0x2A and length == 5 and content[0] == 1:
                result["wisun"] = {
                    "frame_type": content[1],
                    "ufsi": int.from_bytes(content[2:], "little"),
                }
        mac["header_ie_ids"] = elements
    result["header_hex"] = data[:pos].hex()
    return result
