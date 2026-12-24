"""Clear EnOcean Radio Protocol 1 v1.2 subtelegrams, sections 1 and 4."""

import numpy as np
from scipy import signal

NAME = "listen_enocean"
VERSION = 1
MODES = ("enocean",)
RATE = 500000


def _parse(bits):
    data = bytearray()
    for i in range(0, len(bits) - 11, 12):
        code = bits[i : i + 12]
        if code[2] == code[3] or code[6] == code[7] or code[10] == code[11]:
            return None
        data.append(int(np.packbits(code[[0, 1, 2, 4, 5, 6, 8, 9]])[0]))
        if code[10]:
            break
    else:
        return None
    # Only fixed-length clear RPS, 1BS and 4BS. Other RORGs may carry protected content.
    if len(data) != {0xF6: 8, 0xD5: 8, 0xA5: 11}.get(data[0]):
        return None
    use_crc = bool(data[-2] & 128)
    if use_crc:
        check = 0
        for b in data[:-1]:
            check ^= b
            for _ in range(8):
                check = ((check << 1) ^ (7 if check & 128 else 0)) & 255
    else:
        check = sum(data[:-1]) & 255
    if check != data[-1]:
        return None
    sender = data[-6:-2].hex()
    return (
        "ERP1 CRC-8" if use_crc else "ERP1 sum8",
        {
            "rorg": data[0],
            "data_hex": data[1:-6].hex(),
            "sender": sender,
            "status": data[-2],
            "repeater_count": data[-2] & 15,
            "frame_hex": data.hex(),
            "symbol_rate": 125000,
            "parties": [{"role": "sender", "value": sender, "scheme": "enocean"}],
        },
    )


def read(iq, rate, mode):
    if mode not in MODES:
        raise ValueError("unknown ERP1 mode")
    if rate < 250000 or len(iq) < rate * 0.0008:
        return
    if rate != RATE:
        iq = signal.resample_poly(iq, RATE, rate)
    # Suppress adjacent channels before thresholding the inverted OOK envelope.
    x = signal.oaconvolve(iq, signal.firwin(65, 105000, fs=RATE), "same")
    power = abs(x)
    floor = float(np.percentile(power, 10))
    peak = float(power.max())
    if peak < 2 * floor or not peak:
        return
    sync = np.array([int(c) for c in "101010101001"], dtype=np.uint8).tobytes()
    found = {}
    for phase in range(4):
        bits = (power[phase::4] < (floor + peak) * 0.5).astype(np.uint8)
        stream = bits.tobytes()
        start = 0
        while (pos := stream.find(sync, start)) >= 0:
            start = pos + 1
            if item := _parse(bits[pos + 12 : pos + 12 + 12 * 11]):
                at = 4 * pos + phase
                if not any(k in found for k in range(at - 4, at + 5)):
                    found[at] = item
    for at, (check, fields) in sorted(found.items()):
        yield at / RATE, check, fields
