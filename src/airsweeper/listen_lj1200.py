"""LJ1200 tower frames on FM. Format references in DSheirer/sdrtrunk:
SyncPattern, CRCLJ and LJ1200Message. Only the function and address have CRC cover.
The second measured layout uses the binary BCH(63,45) generator from Jiang,
A Practical Guide to Error-Control Coding Using MATLAB, shortened by three bits.
"""

import numpy as np
from scipy import ndimage, signal

NAME = "lj1200"
VERSION = 2
MODES = (NAME,)
_FS = 48000
_ALPHABET = "0123456789ACDEFGHJKLMNPQRSTUVWXY"
_FUNCTIONS = {
    1: "speed-up",
    2: "tower-test",
    3: "deactivate",
    4: "activate",
    5: "transponder-test-reply",
    6: "transponder-test-command",
    7: "quiet",
    12: "alternate-deactivate",
    15: "track-pulse",
}


def _crc(data):
    remainder = 0
    for octet in data:
        remainder ^= octet << 8
        for _ in range(8):
            remainder = ((remainder << 1) ^ (0x6F63 if remainder & 0x8000 else 0)) & 65535
    return remainder


_CRC = "CRC-16/0x6F63"
_BCH = "BCH(60,42) + odd parity"


def _bch(body):
    # The high nibble supplies one odd parity bit per following octet.
    for index, octet in enumerate(body[1:5]):
        parity = (body[0] >> (7 - index)) & 1
        if (parity + octet.bit_count()) % 2 != 1:
            return False
    remainder = int.from_bytes(body, "big") & ((1 << 60) - 1)
    while remainder.bit_length() > 18:
        remainder ^= 0x782CF << (remainder.bit_length() - 19)
    return remainder == 0


def _check(row):
    crc = _crc(row[4:8]) == int.from_bytes(row[8:], "big")
    if _bch(row[2:]):
        return f"{_BCH} and {_CRC}" if crc else _BCH
    return _CRC if crc else None


def _fields(row, check):
    # An ambiguous check cannot establish the meaning of the information bits.
    if check != _CRC:
        return {
            "type": "tower",
            "sync": "550f",
            "layout": "4 odd parity bits, 42 information bits, 18 BCH bits in wire order",
            "information_bits": f"{int.from_bytes(row[2:], 'big'):064b}"[4:46],
            "frame_hex": row[2:].hex(),
        }

    # The field values run least significant bit first. Reply characters use
    # the address nibbles in transmission order, highest bit of each nibble first.
    value = int(f"{int.from_bytes(row, 'big'):080b}"[::-1], 2)
    address = value >> 36 & 0xFFFFFFF
    function = value >> 32 & 15
    digits = int(f"{address:07x}"[::-1], 16)
    reply = "".join(_ALPHABET[digits >> shift & 31] for shift in (23, 18, 13, 8, 3))
    site = function == 1 and reply[2] == "Y"
    return {
        "type": "tower",
        "sync": "550f",
        "vrc": value >> 16 & 255,
        "lrc": value >> 24 & 255,
        "function": function,
        "function_name": "site-id" if site else _FUNCTIONS.get(function, "unknown"),
        "address": f"{address:07X}",
        "reply_code": reply,
        "crc": value >> 64,
        "frame_hex": row[4:].hex(),
        "layout": "function and address, then CRC in wire order. VRC and LRC unchecked",
        "parties": [
            {
                "scheme": "lj1200-site" if site else "lj1200-address",
                "role": "sender" if site else "receiver",
                "value": f"{address:07X}",
            }
        ],
    }


def _candidates(iq):
    y = signal.oaconvolve(iq, signal.firwin(101, 5500, fs=_FS).astype("f4"), mode="same")
    audio = np.angle(y[1:] * y[:-1].conj())
    audio -= ndimage.uniform_filter1d(audio, 320)
    time = np.arange(len(audio)) / _FS
    low, high = [
        abs(ndimage.uniform_filter1d(audio * np.exp(2j * np.pi * f * time), 40))
        for f in (1195, 1792.5)
    ]
    soft = (low - high) / (low + high + 1e-9)
    # Search single rows so a cut can begin or end inside a train.
    sync = np.unpackbits(np.array([0x55, 0x0F], dtype="u1"))
    for baud in (1190.25, 1200):
        for phase in range(8):
            samples = np.rint(np.arange(phase / 8, len(soft) * baud / _FS, 1) * _FS / baud).astype(
                int
            )
            samples = samples[samples < len(soft)]
            levels = soft[samples]
            bits = levels > 0
            offsets = np.flatnonzero(
                signal.correlate(bits.astype("i1") * 2 - 1, sync.astype("i1") * 2 - 1, mode="valid")
                == 16
            )
            for start in offsets:
                if start + 80 > len(bits):
                    break
                row = np.packbits(bits[start : start + 80]).tobytes()
                check = _check(row)
                if check is None:
                    continue
                strength = np.mean(abs(levels[start : start + 80]))
                if strength > 0.2:
                    # Neighbouring syncs are timing evidence only. No bytes
                    # from a failed neighbour enter the returned frame.
                    distance = abs(offsets - start)
                    neighbours = int(
                        np.count_nonzero((distance > 0) & (distance <= 800) & (distance % 80 == 0))
                    )
                    yield int(samples[start]), (neighbours, strength), baud, row, check


def read(iq, rate, mode):
    """Yield uncorrected tower words with times at their first symbol centre."""
    if mode != NAME or rate < 12000:
        raise ValueError("expected lj1200 at 12 kS/s or more")
    previous = None
    seen: dict[bytes, float] = {}
    for base in range(0, len(iq), 4 * rate):
        first = max(0, base - rate // 2)
        channel = iq[first : base + 4 * rate + rate // 2]
        if len(channel) < rate * 80 / 1200:
            continue
        x = signal.resample_poly(channel, _FS, rate)
        peaks = []
        for candidate in sorted(_candidates(x)):
            if not peaks or candidate[0] - peaks[-1][0] > 60:
                peaks.append(candidate)
            elif candidate[1] > peaks[-1][1]:
                peaks[-1] = candidate
        for at, (neighbours, _), baud, row, check in peaks:
            delay = first / rate + at / _FS
            if not base / rate <= delay < base / rate + 4:
                continue
            fields = _fields(row, check)
            fields["grid_sync_count"] = neighbours + 1
            measures = [
                {"name": "symbol_rate", "unit": "Bd", "value": baud},
                {"name": "row_period", "unit": "s", "value": 80 / baud},
            ]
            if previous is not None:
                gap = delay - previous
                measures.append({"name": "checked_frame_gap", "unit": "s", "value": gap})
            # A repeat is evidence only within this continuous cut. Never
            # require a second transmission or infer a transmitter identity.
            if row in seen:
                measures.append(
                    {"name": "repeat_interval", "unit": "s", "value": delay - seen[row]}
                )
            seen[row] = delay
            previous = delay
            fields["measurements"] = measures
            yield delay, check, fields
