"""KNX RF Ready clear link fields, following rtl_433 m_bus.c parse_block2."""


def link(data):
    """Take only complete, block-checked format A data, with CRC octets removed."""
    if len(data) < 18 or len(data) != data[0] + 1 or data[1:4] != b"\x44\xff\x03":
        return None
    domain = data[4:10].hex()
    src = data[11:13].hex()
    dst = data[13:15].hex()
    group = bool(data[15] & 128)
    return {
        "network": "knx-rf",
        "layout": "KNX RF Ready, EN 13757 format A",
        "complete": True,
        "length": data[0],
        "control": data[1],
        "serial_or_domain": domain,
        "link_control": data[10],
        "source": src,
        "destination": dst,
        "group": group,
        "l_npci": data[15],
        "tpci": data[16] >> 2,
        "apci": (data[16] & 3) << 8 | data[17],
        "header_hex": data[:18].hex(),
        "parties": [
            {"scheme": "knx-individual", "value": domain + "/" + src, "role": "sender"},
            {
                "scheme": "knx-group" if group else "knx-individual",
                "value": domain + "/" + dst,
                "role": "group" if group else "receiver",
            },
            {"scheme": "knx-serial-or-domain", "value": domain, "role": "network"},
        ],
    }
