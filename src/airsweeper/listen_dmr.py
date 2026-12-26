"""Checked DMR data. ETSI TS 102 361-1 clauses 8, 9 and annex B, parts 2 to 4.

Sync and the slot code locate a burst. Neither validates its content.
"""

import binascii
from fractions import Fraction

import numpy as np
from scipy import signal

from airsweeper.detectors import fourfsk as radio

NAME = "dmr-data"
VERSION = 6
RATE = 48_000
SPS = 10  # 4800 symbols/s
DATA_LOOKAHEAD = 8.25  # At most 127 blocks, each up to 64 ms from the last, plus the burst tail.
DATA_EDGE = 0.06  # One slot cycle, enough for the full burst and CACH at a cut.
_PACKET_BLOCKS = (7, 8, 10)
SYNCS = {
    "base station voice": 0x755FD7DF75F7,
    "base station data": 0xDFF57D75DF5D,
    "mobile voice": 0x7F7D5DD57DFD,
    "mobile data": 0xD5D7F77FD757,
    "direct slot 1 voice": 0x5D577F7757FF,
    "direct slot 1 data": 0xF7FDD5DDFD55,
    "direct slot 2 voice": 0x7DFFD5F55D5F,
    "direct slot 2 data": 0xD7557F5FF7F5,
}


def _symbols(word):
    return np.array(
        [{0: 1, 1: 3, 2: -1, 3: -3}[word >> (46 - 2 * i) & 3] for i in range(24)], np.float64
    )


def _discriminator(iq, fs):
    x = np.asarray(iq, np.complex64)
    if fs != RATE:
        r = Fraction(RATE / fs).limit_denominator(5000)
        x = signal.resample_poly(x, r.numerator, r.denominator).astype(np.complex64)
    x = signal.oaconvolve(x, signal.firwin(201, 6000, fs=RATE).astype(np.float32), mode="same")
    fm = np.angle(x[1:] * np.conj(x[:-1])) * (RATE / (2 * np.pi))
    return signal.oaconvolve(fm, np.ones(8) / 8, mode="same")


def _hits(fm):
    """Screen centred correlations at half-symbol fractions before fine timing."""
    if len(fm) < 240:
        return []
    w = np.lib.stride_tricks.sliding_window_view(fm, 231)[::2, ::10]
    symbols = np.array([_symbols(v) for v in SYNCS.values()], dtype="f4")
    centred = symbols - symbols.mean(1, keepdims=True)
    denom = np.linalg.norm(centred, axis=1)
    unit = (centred / denom[:, None]).T

    def candidates():
        # Keep the 24-tap matrix hot. Carry the global index across blocks
        # so that repeats and fine timing use exactly the original window.
        for base in range(0, len(w), 4096):
            x = np.ascontiguousarray(w[base : base + 4096], dtype="f4")
            x -= x.mean(1, keepdims=True)
            norm = np.sqrt(np.maximum(np.einsum("ij,ij->i", x, x), 1e-4))
            idx, kind = np.nonzero(x @ unit > 0.83 * norm[:, None])
            yield from zip(idx + base, kind, strict=True)

    found = []
    last = {}
    for at, k in candidates():
        if at * 2 - last.get(k, -999) < 20:
            continue
        p = symbols[k]
        start = max(0, at * 2 - 1)
        m = np.lib.stride_tricks.sliding_window_view(fm[start : start + 241], 231)[:, ::10]
        means = m.mean(1)
        dev = m - means[:, None]
        dot = dev @ centred[k]
        scores = dot / np.maximum(np.linalg.norm(dev, axis=1) * denom[k], 1e-5)
        best = scores.argmax()
        gain = dot[best] / denom[k] ** 2
        if scores[best] < 0.85 or not 450 < gain < 850:
            continue
        j = int(start + best)
        last[k] = j
        off = float(means[best] - gain * p.mean())
        sliced = np.clip(np.rint(((m[best] - off) / gain + 3) / 2) * 2 - 3, -3, 3)
        found.append((j, list(SYNCS)[k], int((sliced != p).sum()), off))
    return sorted(found)


def _embedded(dibits):
    """Require a full B through E sequence, four matching EMB codes and valid LC."""
    parts: list[radio.Ints] = []
    colour = None
    for step, lcss in enumerate((1, 3, 3, 2, 0), 1):
        middle = dibits(288 * step, 24)
        if len(middle) != 24:
            break
        bits = np.unpackbits(middle[:, None], axis=1)[:, -2:].ravel()
        word, distance = radio.residue_16_7().nearest(int(radio.number(np.r_[bits[:8], bits[40:]])))
        if not distance and word & 4 and word & 3 == lcss:
            # An exact privacy indication vetoes audio even if the LC is incomplete.
            return word >> 3, None, step
        if step == 5 or distance or word & 7 != lcss or colour not in (None, word >> 3):
            # Keep looking for privacy even after a damaged fragment.
            continue
        colour = word >> 3
        parts.append(bits[8:40])
    if len(parts) != 4:
        return None
    lc = radio._embedded_control(parts)
    if lc is None or lc[0] & 192 or (lc[1] and tuple(lc[:2]) not in _VENDOR_LINKS):
        return None
    return colour, bytes(lc.astype(np.uint8)), 0


def _alias(frames):
    first = frames[0]
    encoding = first[2] >> 6
    length = first[2] >> 1 & 31
    data = first[3:] + b"".join(part[2:] for part in frames[1:])
    unit = (7, 8, 8, 16)[encoding]
    if not length or length * unit > len(data) * 8 + (encoding == 0):
        return None
    if not encoding:
        return bytes(list(_bits(first[2:3] + data, [7] + [7] * length))[1:]).decode("ascii")
    try:
        return data[: length * (unit // 8)].decode(
            ("ascii", "latin1", "utf-8", "utf-16-be")[encoding]
        )
    except UnicodeError:
        return None


_VENDOR_LINKS = {(4, 16), (9, 104)}


def _link(t, key, raw, calls, aliases):
    """Associate only consecutive superframes from this slot and colour."""
    op = raw[0]
    if (op, raw[1]) == (9, 104):
        return {
            "type": "channel grant",
            "variant": "Hytera XPT",
            "channel": raw[2] >> 4,
            "free_repeater": raw[3] >> 4,
            "handshake": raw[3] & 15,
            "source": int.from_bytes(raw[7:]),
            "destination": int.from_bytes(raw[4:6]),
        }
    wide_area = (op, raw[1]) == (4, 16)
    if op in (0, 3) or wide_area:
        aliases.pop(key, None)
        details = {
            "source": int.from_bytes(raw[6:]),
            "destination": int.from_bytes(raw[3:6]),
            "group": op == 0,
            "service_options": raw[2],
            "protected": bool(raw[2] & 64),
        }
        if wide_area:
            details.update(
                variant="Linked Capacity Plus",
                group=True,
                rest_slot=raw[6] & 31,
                source=int.from_bytes(raw[7:]),
                destination=raw[5],
            )
        calls[key] = (t, details)
        return {"type": "voice link header", **details}
    last, details = calls.get(key, (-10, {}))
    if t - last > 0.37 or details.get("protected"):
        return None
    calls[key] = (t, details)
    if op == 8 and raw[2] < 16:
        lon = int.from_bytes(raw[2:6]) & 0x1FFFFFF
        return {
            **details,
            "type": "embedded GPS",
            "position_format": "dmr-gps",
            "error_code": raw[2] >> 1,
            "longitude": ((lon ^ 0x1000000) - 0x1000000) * 360 / 2**25,
            "latitude": int.from_bytes(raw[6:], signed=True) * 180 / 2**24,
        }
    if op not in (4, 5, 6, 7):
        return None
    previous, frames = aliases.pop(key, (t, []))
    if op == 4:
        frames = []
    elif len(frames) != op - 4 or abs(t - previous - 0.36) > 0.004:
        return None
    frames.append(raw)
    if (text := _alias(frames)) is None:
        aliases[key] = t, frames
        return None
    return {
        **details,
        "type": "talker alias",
        "text": text,
        "alias_format": frames[0][2] >> 6,
        "alias_length": frames[0][2] >> 1 & 31,
        "blocks_hex": [frame.hex() for frame in frames],
    }


def _system(code):
    """Fourteen transmitted MODEL, NET and SITE bits, TS 102 361-4 table 6.5."""
    model = code >> 12
    width = (3, 5, 8, 10)[model]
    return {
        "model": ("tiny", "small", "large", "huge")[model],
        "network": (code & 4095) >> width,
        "site": code & ((1 << width) - 1),
    }


def _short_fields(value):
    """TS 102 361-4 tables 7.33 and 7.34 and published vendor short link formats."""
    op = value >> 24
    data = {"type": "short link control", "short_opcode": op}
    if op in (2, 3):
        data.update(
            variant="Tier III", **_system(value >> 10 & 16383), common_slot_counter=value & 511
        )
        if op == 2:
            data.update(service="control channel", registration_required=bool(value & 512))
        else:
            data.update(service="payload channel", composite_control=bool(value & 512))
    elif op in (9, 10):
        data.update(
            variant="Connect Plus",
            service="control channel" if op == 10 else "traffic channel",
            network=value >> 12 & 4095,
            site=value >> 4 & 255,
        )
    elif op == 15 and value >> 16 & 255 == 16:
        data.update(
            variant="Capacity Plus",
            service="rest channel",
            rest_slot=value >> 8 & 31,
            site=value >> 3 & 31,
        )
    elif op == 8 and value >> 16 & 255 in (0, 104):
        data.update(
            variant="Hytera XPT",
            service="repeater status",
            free_repeater=value >> 12 & 15,
            priority_repeater=value >> 8 & 15,
            priority_hash=value & 255,
        )
    else:
        return None
    return data


def _short_link(dibits, first_slot):
    """Four consecutive CACH fragments. No repair or state across missing bursts."""
    parts = []
    for k, expected in enumerate((1, 3, 3, 2)):
        piece = dibits(k * 144 - 66, 12)
        if len(piece) != 12:
            return None
        bits = np.unpackbits(piece[:, None], axis=1)[:, -2:].ravel()
        a, b, c, d, p, q, r = map(int, bits[[0, 4, 8, 12, 14, 18, 22]])
        if (
            b != (first_slot ^ (k & 1))
            or 2 * c + d != expected
            or (p, q, r) != (a ^ b ^ c, b ^ c ^ d, a ^ b ^ d)
        ):
            return None
        parts.append(bits[[1, 2, 3, 5, 6, 7, 9, 10, 11, 13, 15, 16, 17, 19, 20, 21, 23]])
    # TS 102 361-1 BPTC(68,36), table B.13 and clause B.3.7.
    matrix = np.concatenate(parts).reshape(17, 4).T
    if np.bitwise_xor.reduce(matrix, axis=0).any():
        return None
    checks = np.array([27, 31, 29, 28, 14, 7, 17, 26, 13, 20, 10, 5], dtype=np.uint8)
    info = matrix[:3, :12]
    if np.any(np.bitwise_xor.reduce(info * checks, axis=1) != radio.number(matrix[:3, 12:])):
        return None
    word = int(radio.number(info.ravel()))
    remainder = word
    for shift in range(27, -1, -1):
        if remainder & (256 << shift):
            remainder ^= 0x107 << shift
    if remainder:
        return None
    fields = _short_fields(word >> 8)
    if fields is not None:
        fields.update(
            frame_hex=(word << 4).to_bytes(5).hex(), layout="28 short LC bits, CRC-8, four pad bits"
        )
    return fields


def _bursts(x, fs):
    if len(x) < 0.030 * fs:
        return
    fm = _discriminator(x, fs)
    hits = _hits(fm)
    # Use exact sample positions for the two halves of slot type around data sync.
    times = np.array([v[0] for v in hits])
    for j, name, errors, offset in hits:
        if errors:
            d = abs(times - j)
            if errors > 3 or not np.any(
                (d > 720) & (d < 48000) & (abs(d - np.rint(d / 1440) * 1440) < 48)
            ):
                continue
        attrs = {"kind": "voice" if "voice" in name else "data", "sync_errors": errors}
        if "slot" in name:
            attrs["slot"] = int(name.split()[2])

        # BS CACH TACT. Accept only an exact Hamming(7,4) word.
        def dibits(i, n, j=j, offset=offset):
            a = fm[j + i * 10 : j + (i + n) * 10 : 10] - offset
            return (a < 0).astype("u1") * 2 + (abs(a) > 1296)

        short = None
        if name.startswith("base") and j >= 660:
            bits = np.unpackbits(dibits(-66, 12)[:, None], axis=1)[:, -2:].ravel()
            a, b, c, d, p, q, r = map(int, bits[[0, 4, 8, 12, 14, 18, 22]])
            if (p, q, r) == (a ^ b ^ c, b ^ c ^ d, a ^ b ^ d):
                attrs["slot"] = 1 + b
                if (c, d) == (0, 1):
                    short = _short_link(dibits, b)
        if attrs["kind"] == "voice" and (embedded := _embedded(dibits)):
            attrs.update(colour=embedded[0], slot_type=None)
            if embedded[2]:
                attrs["privacy_step"] = embedded[2]
            yield j, attrs, embedded[1]
        if attrs["kind"] == "data" and j >= 50 and j + 290 < len(fm):
            code = 0
            for v in np.r_[dibits(-5, 5), dibits(24, 5)]:
                code = code * 4 + int(v)
            if radio.golay_20_8().nearest(code)[1] == 0:
                attrs["colour"] = code >> 16
                attrs["slot_check"] = "pass"
                attrs["slot_type"] = (code >> 12) & 15
                if j >= 540 and j + 780 < len(fm):
                    bits = np.r_[dibits(-54, 49), dibits(29, 49)]
                    yield j, attrs, bits
        if short is not None:
            yield j, {"kind": "CACH", "slot_type": -1, "colour": attrs.get("colour")}, short


_MASKS = {0: 0x6969, 3: 0xA5A5, 4: 0xAAAA, 6: 0xCCCC, 11: 0x3333}


def _checked(dibits, kind):
    """Keep the systematic read even if parity symbols were damaged."""
    air = np.unpackbits(dibits[:, None], axis=1)[:, -2:].ravel()
    v = air[np.arange(196) * 181 % 196]
    direct = np.r_[v[4:12], v[16:136].reshape(8, 15)[:, :11].ravel()]
    for info in (direct, radio.block_decode(air)):
        if info is None:
            continue
        raw = np.packbits(info).tobytes()
        if binascii.crc_hqx(raw[:10], 0) ^ 0xFFFF ^ _MASKS[kind] == int.from_bytes(raw[10:]):
            return raw
    return None


def _header(b):
    fmt = b[0] & 15
    if fmt == 15:
        return {
            "type": "proprietary header",
            "sap": b[0] >> 4,
            "manufacturer": b[1],
            "packet_format": fmt,
        }
    info = {
        "type": "packet header",
        "packet_format": fmt,
        "group": bool(b[0] & 128),
        "response": bool(b[0] & 64),
        "destination": int.from_bytes(b[2:5]),
        "source": int.from_bytes(b[5:8]),
        "sap": b[1] >> 4,
    }
    if fmt in (2, 3):
        info.update(
            blocks=b[8] & 127,
            full=bool(b[8] & 128),
            padding_bits=((b[0] & 16) | (b[1] & 15)) * 8,
            fragment=b[9] & 15,
        )
        if fmt == 3:
            info.update(resync=bool(b[9] & 128), sequence=b[9] >> 4 & 7)
    elif fmt == 1:
        info.update(
            type="response",
            blocks=b[8] & 127,
            response_class=b[9] >> 6,
            response_type=b[9] >> 3 & 7,
            status=b[9] & 7,
        )
    elif fmt in (13, 14):
        count = (b[0] & 48) | (b[1] & 15)
        info.update(blocks=count)
        if fmt == 14:
            info.update(source_port=b[8] >> 5, destination_port=b[8] >> 2 & 7)
            if not count:
                return dict(info, type="status or precoded", status=int.from_bytes(b[8:10]) & 1023)
        else:
            info.update(defined_format=b[8] >> 2)
        info.update(
            type="defined short data" if fmt == 13 else "raw short data",
            resync=bool(b[8] & 2),
            full=bool(b[8] & 1),
            padding_bits=b[9],
        )
    elif fmt == 0:
        info.update(
            type="UDT",
            udt_format=b[1] & 15,
            blocks=(b[8] & 3) + 1,
            padding_bits=(b[8] >> 3) * 4,
            supplementary=bool(b[9] & 128),
            protected=bool(b[9] & 64),
            opcode=b[9] & 63,
        )
    return info


def _vendor(raw, info):
    """Motorola CSBK layouts as documented by SDRTrunk and DSD-FME."""
    op = info["opcode"]
    if raw[1] == 6:
        service = {
            1: "neighbours",
            3: "voice grant",
            6: "data grant",
            12: "termination",
            17: "registration request",
            18: "registration response",
            24: "affiliation",
        }.get(op)
        if not service:
            return info
        info.update(variant="Connect Plus", service=service)
        first = int.from_bytes(raw[2:5])
        if op == 1:
            info.update(neighbours=[b & 63 for b in raw[2:7] if b & 63])
        elif op in (6, 12):
            info.update(destination=first)
        else:
            info.update(
                source=first, destination=int.from_bytes(raw[5:8]), group=op == 24, options=raw[9]
            )
        if op in (3, 6):
            grant = raw[8 if op == 3 else 5]
            info.update(channel=grant >> 4, grant_slot=1 + (grant >> 3 & 1))
            if op == 3:
                info.update(group={2: True, 3: False}.get(raw[9]))
    elif raw[1] == 16 and op in (31, 32, 59, 61, 62):
        info.update(variant="Capacity Plus")
        if op in (31, 32, 61):
            info.update(
                service={31: "call alert", 32: "call alert acknowledgement", 61: "preamble"}[op],
                destination=int.from_bytes(raw[4:7]),
                source=int.from_bytes(raw[7:10]),
                group=op == 61 and bool(raw[2] & 64),
            )
            if op == 61:
                info.update(blocks=raw[3], data_follows=bool(raw[2] & 128))
        else:
            info.update(segment=raw[2] >> 6, rest_slot=raw[2] & 31)
            if op == 59:
                info.update(
                    service="neighbours",
                    asynchronous=bool(raw[3] & 128),
                    neighbour_count=raw[3] & 7,
                    site=raw[3] >> 3 & 15,
                    neighbours=[
                        {"site": v >> 4, "rest_slot": v & 15}
                        for v in raw[4 : 4 + min(raw[3] & 7, 6)]
                        if v >> 4
                    ],
                )
                if info["neighbours"]:
                    info["linked_sites"] = True
            else:
                info.update(service="site status")
                if info["segment"] == 3:
                    info.update(_activity(raw[3:10]))
    return info


def _activity(data):
    active = []
    it = iter(data)
    try:
        for size in (1, 2):
            for bank in (0, 8):
                if size == 2 and not next(it):
                    continue
                mask = next(it)
                for i in range(8):
                    if mask & (128 >> i):
                        dest = next(it)
                        if size == 2:
                            dest = dest * 256 + next(it)
                        active.append(
                            {"logical_slot": bank + i + 1, "destination": dest, "group": size == 1}
                        )
    except StopIteration:
        return {"partial_activity": active}
    return {"activity": active}


def _fields(raw, kind):
    if kind == 0:
        # PI destination group occupies bits 56 to 79.
        return {
            "type": "privacy header",
            "protected": True,
            "destination": int.from_bytes(raw[7:10]) or None,
            "group": True,
        }
    if kind == 11:
        return _lip(raw[:10])
    if kind == 6:
        return _header(raw)
    op = raw[0] & 63
    info = {
        "type": "CSBK" if kind == 3 else "MBC header",
        "opcode": op,
        "feature_set": raw[1],
        "last": bool(raw[0] & 128),
        "protected": bool(raw[0] & 64),
    }
    if kind == 3 and raw[1] == 104 and op in (10, 11):
        # XPT uses a sequence number in place of LB and PF. Slot addresses
        # are only eight-bit hashes and must never become radio identities.
        sequence = raw[0] >> 6
        info.pop("last")
        info.update(variant="Hytera XPT", protected=False, sequence=sequence)
        if op == 10:
            info.update(
                service="site state",
                free_repeater=raw[2] >> 4,
                states=[raw[2] & 15, raw[3] >> 4, raw[3] & 15],
                slot_hashes=list(raw[4:10]),
                slot_states=[
                    {
                        "logical_slot": sequence * 6 + i + 1,
                        "state": int.from_bytes(raw[2:4]) >> (10 - 2 * i) & 3,
                        "target_hash": raw[4 + i],
                    }
                    for i in range(6)
                ]
                if sequence < 3
                else [],
            )
        else:
            info.update(
                service="adjacent sites",
                neighbours=[
                    {"site": raw[i] >> 3, "free_repeater": raw[i + 1] >> 4}
                    for i in range(2, 10, 2)
                    if raw[i] >> 3
                ],
            )
        return info
    if info["protected"]:
        return info
    # Hytera Aloha and announcement CSBKs retain the standard system fields.
    hytera = kind == 3 and (raw[1], op) in ((104, 25), (104, 40), (8, 40))
    if raw[1] and not hytera:
        return _vendor(raw, info) if kind == 3 else info
    target = int.from_bytes(raw[4:7])
    source = int.from_bytes(raw[7:10])
    if 48 <= op <= 56:
        info.update(
            channel=int.from_bytes(raw[2:4]) >> 4,
            grant_slot=1 + (raw[3] >> 3 & 1),
            destination=target,
            source=source,
            group=op in (49, 50, 52, 56),
            grant_flags=raw[3] & 7,
            emergency=bool(raw[3] & 2),
            offset=bool(raw[3] & 1),
        )
    elif op == 57:
        info.update(
            mask=raw[3] >> 2 & 31,
            registration_required=bool(raw[4] & 16),
            backoff=raw[4] & 15,
            channel=int.from_bytes(raw[5:7]) & 4095,
            destination=source,
            group=False,
        )
    elif op == 61:
        info.update(
            data_follows=bool(raw[2] & 128),
            group=bool(raw[2] & 64),
            blocks=raw[3],
            destination=target,
            source=source,
        )
    elif op == 25:
        info.update(
            synchronised=bool(raw[2] & 32),
            version=raw[2] >> 2 & 7,
            offset=bool(raw[2] & 2),
            connected=bool(raw[2] & 1),
            mask=raw[3] >> 3,
            service_function=raw[3] >> 1 & 3,
            random_wait=(raw[3] & 1) * 8 + (raw[4] >> 5),
            registration_required=bool(raw[4] & 16),
            backoff=raw[4] & 15,
            system=int.from_bytes(raw[5:7]),
            target=source,
        )
    elif op == 40:
        info.update(
            announcement=raw[2] >> 3,
            broadcast_parameters_1=int.from_bytes(raw[2:5]) >> 5 & 16383,
            registration_required=bool(raw[4] & 16),
            backoff=raw[4] & 15,
            system=int.from_bytes(raw[5:7]),
            broadcast_parameters_2=source,
        )
        if info["announcement"] == 6:
            info.update(
                service="adjacent site",
                neighbour={
                    **_system(info["broadcast_parameters_1"]),
                    "connected": bool(raw[7] & 64) if raw[7] & 128 else None,
                    "confirmed_priority": raw[7] >> 3 & 7,
                    "adjacent_priority": raw[7] & 7,
                    "channel": int.from_bytes(raw[8:10]) & 4095,
                },
            )
    elif op in (28, 31):
        service = raw[3] & 15
        options = raw[2] >> 1
        info.update(
            service_options=options,
            service_kind=service,
            service_flag=bool(raw[2] & 1),
            service_detail=raw[3] >> 4,
            target=target,
        )
        if op == 31 or service < 13:
            info.update(source=source)
        if service < 6 or op == 28:
            info.update(
                destination=target, group=bool(raw[3] & 64) if op == 28 else bool(service & 1)
            )
        if op == 31 and service == 14:
            info.update(
                service="registration",
                register=bool(options & 1),
                ip_inform=bool(options & 16),
                power_save=options >> 1 & 7,
            )
        elif op == 28 and service < 4:
            info.update(service="radio check", ambient_listening=bool(raw[3] & 128))
        elif service == 7:
            info.update(service="status", status=(options & 31) * 4 + (raw[3] >> 4 & 3))
    elif op in (32, 33, 34, 35):
        info.update(
            response_info=raw[2] >> 1,
            reason=int.from_bytes(raw[2:4]) >> 1 & 255,
            destination=target,
            additional_info=source,
            group=False,
        )
    if "system" in info:
        info.update(
            variant="Hytera Tier III" if hytera else "Tier III",
            **_system(info["system"] >> 2),
            partition=info["system"] & 3,
        )
    return info


def _timed_bursts(iq, rate, data_before, data_after):
    # A sync timestamp lies 11.25 ms after the burst starts; the CACH starts
    # earlier still. Only recover data bursts clipped by an outer cut here.
    edge = round(rate * DATA_EDGE)
    end = len(iq) / rate
    supplement = []
    if data_before is not None and len(data_before):
        head = data_before[-edge:]
        for j, attrs, bits in _bursts(np.concatenate([head, iq[:edge]]), rate):
            t = j / RATE - len(head) / rate
            if 0 <= t < 0.02 and attrs["slot_type"] == 6:
                supplement.append((t, attrs, bits))
    if data_after is not None and len(data_after):
        tail = iq[-edge:]
        for j, attrs, bits in _bursts(np.concatenate([tail, data_after[:edge]]), rate):
            t = (len(iq) - len(tail)) / rate + j / RATE
            if end - 0.02 <= t < end and attrs["slot_type"] in (6, *_PACKET_BLOCKS):
                supplement.append((t, attrs, bits))
    for start in range(0, len(iq), 4 * rate):
        pad = min(start, rate // 16)
        part = iq[start - pad : start + 4 * rate + rate // 3]
        bursts = (
            (start / rate + delay, attrs, bits)
            for j, attrs, bits in _bursts(part, rate)
            if 0 <= (delay := j / RATE - pad / rate) < 4
        )
        local = [hit for hit in supplement if start / rate <= hit[0] < start / rate + 4]
        if not local:
            yield bursts
            continue
        normal = list(bursts)
        for t, attrs, bits in local:
            if not any(
                b["slot_type"] == attrs["slot_type"] and abs(at - t) < 0.001 for at, b, _ in normal
            ):
                normal.append((t, attrs, bits))
        yield sorted(normal, key=lambda hit: hit[0])


def _data_block(pending, key, t, kind, dibits):
    if key not in pending:
        return
    previous, header, parts = pending.pop(key)
    if abs(t - previous - 0.06) > 0.004 or (header["packet_format"] == 0 and kind != 7):
        return
    chunk = _block(dibits, kind)
    if chunk is None:
        return
    confirmed = header["packet_format"] == 3 or (
        header["packet_format"] in (13, 14) and header["response"]
    )
    if confirmed and not _confirmed(chunk, kind, len(parts)):
        return
    parts.append(chunk)
    if len(parts) < header["blocks"]:
        pending[key] = t, header, parts
    elif len({len(part) for part in parts}) == 1:
        body = b"".join(p[2:] if confirmed else p for p in parts)
        payload = _payload(header, body)
        if payload is None:
            return
        if not payload.get("protected"):
            header["blocks_hex"] = [p.hex() for p in parts]
            header["block_check"] = "CRC-9 and serial" if confirmed else "message only"
        header.update(payload)
        header["data_rate"] = {7: "1/2", 8: "3/4", 10: "1"}[kind]


def _finish_data(iq, rate, after, pending):
    if not pending or after is None or not len(after):
        return
    end = len(iq) / rate
    deadline = max(t + (h["blocks"] - len(parts)) * 0.064 for t, h, parts in pending.values())
    need = min(DATA_LOOKAHEAD, deadline + DATA_EDGE - end)
    if need <= 0:
        return
    tail = iq[-round(rate * DATA_EDGE) :]
    origin = (len(iq) - len(tail)) / rate
    for j, attrs, bits in _bursts(np.concatenate([tail, after[: round(rate * need)]]), rate):
        t = origin + j / RATE
        if t < end:
            continue
        kind = attrs["slot_type"]
        if kind in _PACKET_BLOCKS:
            _data_block(pending, (attrs.get("slot"), attrs["colour"]), t, kind, bits)
        elif not (kind is None and bits is None) and kind != -1:
            pending.pop((attrs.get("slot"), attrs["colour"]), None)
        if not pending:
            break


def read(iq, rate, mode="dmr", *, privacy=None, data_before=None, data_after=None, data_owned=0.0):
    """Return sync-timed rows and CRC totals. Optional guards belong only to packet data."""
    if mode not in ("dmr", NAME) or rate <= 0:
        raise ValueError("expected DMR mode and positive sample rate")
    rows = []
    good = bad = 0
    pending = {}
    controls = {}
    calls, aliases, activity = {}, {}, {}
    for bursts in _timed_bursts(iq, rate, data_before, data_after):
        for t, attrs, dibits in bursts:
            kind = attrs["slot_type"]
            if kind == -1:
                check = "four TACT, BPTC(68,36) and CRC-8"
                first = max(0, round((t - 66 * SPS / RATE) * rate))
                power = float(np.mean(np.abs(iq[first : first + round(0.12 * rate)]) ** 2))
                dibits.update(
                    level_db=round(10 * np.log10(max(power, 1e-15)), 2),
                    kind="CACH",
                    colour=attrs["colour"],
                    slot=None,
                    integrity=check,
                    decoder=NAME,
                    decoder_version=VERSION,
                    width_hz=12500,
                )
                rows.append((t, check, dibits))
                good += 1
                continue
            key = attrs.get("slot"), attrs["colour"]
            if kind is None and dibits is None:
                if privacy is not None:
                    # The A sync owns this chunk, but EMB is on B through F.
                    at = t + attrs["privacy_step"] * 288 * SPS / RATE
                    privacy.append(
                        (
                            at,
                            {
                                "type": "privacy header",
                                "protected": True,
                                "slot": key[0],
                                "colour": key[1],
                            },
                        )
                    )
                continue
            previous_control = controls.pop(key, None)
            if kind == 5 and previous_control:
                previous, header, blocks = previous_control
                if abs(t - previous - 0.06) > 0.004 or len(blocks) >= 3:
                    continue
                block = _block(dibits, kind)
                if block is None:
                    continue
                blocks.append(block)
                if not block[0] & 128:
                    controls[key] = (t, header, blocks)
                    continue
                message = b"".join(blocks)
                if binascii.crc_hqx(message[:-2], 0) ^ 65535 != int.from_bytes(message[-2:]):
                    continue
                if len(blocks) == 1 and header["opcode"] in (*range(48, 58), 40):
                    if block[0] & 127 != header["opcode"]:
                        continue
                    header.update(grant_colour=block[1] & 15, definition_type=block[2] >> 4)
                    if not header["definition_type"]:
                        _, channel, tx, tx_part, rx, rx_part = _bits(
                            block, [22, 12, 10, 13, 10, 13]
                        )
                        if max(tx_part, rx_part) < 8000:
                            header.update(
                                absolute_channel=channel,
                                tx_hz=tx * 1000000 + tx_part * 125,
                                rx_hz=rx * 1000000 + rx_part * 125,
                            )
                            header["measurements"] = [
                                {"name": k, "value": header[k], "unit": "Hz"}
                                for k in ("tx_hz", "rx_hz")
                            ]
                header.update(blocks_hex=[v.hex() for v in blocks], message_check="CRC-16")
                continue
            if kind in _PACKET_BLOCKS:
                _data_block(pending, key, t, kind, dibits)
                continue
            pending.pop(key, None)
            if kind == 6 and t < data_owned:
                continue
            if kind in (None, 1, 2):
                check = "EMB, BPTC and LC sum"
                if kind is None:
                    raw = dibits
                else:
                    if kind == 2:
                        calls.pop(key, None)
                        aliases.pop(key, None)
                    air = np.unpackbits(dibits[:, None], axis=1)[:, -2:].ravel()
                    info = radio.block_decode(air)
                    if info is None:
                        continue
                    if kind == 2:
                        info[72:] ^= np.tile(np.unpackbits(np.array([15], dtype="u1")), 3)
                    control = radio._header_control(info)
                    if control is None or tuple(control[:2]) not in {
                        (0, 0),
                        (3, 0),
                        *_VENDOR_LINKS,
                    }:
                        continue
                    raw = bytes(control.astype(np.uint8))
                    check = "slot Golay, BPTC and RS(12,9)"
                fields = _link(t, key, raw, calls, aliases)
                if fields is None:
                    continue
                if kind == 2 and fields["type"] == "voice link header":
                    fields["type"] = "voice link terminator"
                    calls.pop(key, None)
                if not fields.get("protected"):
                    fields.update(frame_hex=raw.hex(), layout="72 link control bits")
            else:
                if kind not in _MASKS:
                    continue
                raw = _checked(dibits, kind)
                if raw is None:
                    bad += 1
                    continue
                good += 1
                check = "DMR slot Golay and CRC-16"
                fields = _fields(raw, kind)
                if kind == 0:
                    calls.pop(key, None)
                    aliases.pop(key, None)
                if fields.get("service") == "site status":
                    segment = fields["segment"]
                    previous, blocks = activity.pop(key, (-1, []))
                    if segment == 2:
                        activity[key] = (t, [raw])
                    elif (
                        segment in (0, 1)
                        and blocks
                        and len(blocks) < 8
                        and abs(t - previous - 0.06) < 0.004
                        and blocks[0][2] & 31 == raw[2] & 31
                    ):
                        blocks.append(raw)
                        if segment == 1:
                            fields.update(_activity(b"".join(block[3:10] for block in blocks)))
                            fields["blocks_hex"] = [block.hex() for block in blocks]
                        else:
                            activity[key] = (t, blocks)
                if (
                    not fields.get("protected")
                    and (not fields.get("feature_set") or "variant" in fields)
                    and fields.get("packet_format") != 15
                    and (kind != 11 or "elapsed_code" in fields)
                ):
                    fields.update(
                        frame_hex=raw.hex(), layout="80 information bits and masked CRC-16"
                    )
            begin = max(0, round((t - 0.01125) * rate))
            power = float(np.mean(np.abs(iq[begin : begin + round(rate * 0.0275)]) ** 2))
            fields.update(
                attrs,
                integrity=check,
                decoder=NAME,
                decoder_version=VERSION,
                width_hz=12500,
                level_db=round(10 * np.log10(max(power, 1e-15)), 2),
            )
            if (
                kind == 4
                and not fields["last"]
                and not fields["protected"]
                and not fields["feature_set"]
            ):
                controls[key] = (t, fields, [])
            if kind in _MASKS:
                fields["crc"] = "pass"
            rows.append((t, check, fields))
            if (
                kind == 6
                and fields.get("blocks")
                and fields["packet_format"] in (0, 2, 3, 13, 14)
                and (fields["packet_format"] == 0 or fields["sap"] in (0, 2, 3, 4, 5, 10))
                and not fields.get("protected")
            ):
                pending[key] = t, fields, []
    _finish_data(iq, rate, data_after, pending)
    for _, _, fields in rows:
        for key in ("slot", "source", "destination", "group"):
            fields.setdefault(key, None)
        parties = []
        for key, scheme, role in (
            ("source", "dmr-radio", "sender"),
            (
                "destination",
                "dmr-group" if fields["group"] else "dmr-radio",
                "group" if fields["group"] else "receiver",
            ),
            ("ip_source", "ip", "sender"),
            ("ip_destination", "ip", "receiver"),
        ):
            if fields.get(key) is not None and not (
                key == "destination" and fields["group"] is None
            ):
                parties.append({"scheme": scheme, "role": role, "value": str(fields[key])})
        for active in fields.get("activity", []):
            if active["group"]:
                parties.append(
                    {"scheme": "dmr-group", "role": "group", "value": str(active["destination"])}
                )
        fields["parties"] = parties
    return rows, (good, bad)


# ETSI TS 102 361-1 tables B.7 to B.9. Constellation points encoded as two dibits.
_POINTS = (2, 10, 7, 15, 14, 6, 11, 3, 13, 5, 8, 0, 1, 9, 4, 12)
_TRANSITIONS = (0, 8, 4, 12, 2, 10, 6, 14)
_ORDER = [i for col in range(4) for i in range(col, 49, 4)]


def _block(dibits, kind):
    if kind == 8:
        points = np.empty(49, np.uint8)
        points[_ORDER] = dibits[::2] * 4 + dibits[1::2]
        state = 0
        value = 0
        for pair in points:
            point = _POINTS.index(int(pair))
            if point % 2 != ((state >> 1) ^ (state >> 2)) & 1:
                return None
            state = (_TRANSITIONS.index(point & 14) - 2 * (state & 1) - (state & 4)) % 8
            value = value << 3 | state
        return None if state else (value >> 3).to_bytes(18)
    air = np.unpackbits(dibits[:, None], axis=1)[:, -2:].ravel()
    if kind == 10:
        return np.packbits(np.r_[air[:96], air[100:]]).tobytes()
    info = radio.block_decode(air)
    return None if info is None else np.packbits(info).tobytes()


def _confirmed(block, kind, index):
    if block[0] >> 1 != index:
        return False
    reg = 0
    for byte, width in [*((v, 8) for v in block[2:]), (index, 7)]:
        reg ^= byte << (9 - width)
        for _ in range(width):
            reg = ((reg << 1) ^ (0x59 if reg & 256 else 0)) & 511
    return (reg ^ 511 ^ {7: 0xF0, 8: 0x1FF, 10: 0x10F}[kind]) == (int.from_bytes(block[:2]) & 511)


def _bits(data, widths):
    n = len(data) * 8
    value = int.from_bytes(data)
    for width in widths:
        n -= width
        yield value >> n & ((1 << width) - 1)


def _nmea(data):
    if len(data) not in (10, 22) or data[0] & 128:
        return {}
    widths = [1, 1, 1, 7, 7, 6, 14, 8, 6, 14, 5, 6, 3 if len(data) == 10 else 6]
    _, n, e, valid, speed, lat, m1, f1, lon, m2, f2, hour, minute, second = _bits(
        data, [1, *widths]
    )
    if len(data) == 10:
        second *= 10
    if (
        not valid
        or lat >= 90
        or lon >= 180
        or max(m1, m2, minute, second) >= 60
        or max(f1, f2) >= 10000
        or hour >= 24
    ):
        return {}
    result = {
        "position_format": "dmr-udt",
        "latitude": (lat + (m1 + f1 / 10000) / 60) * (1 if n else -1),
        "longitude": (lon + (m2 + f2 / 10000) / 60) * (1 if e else -1),
        "fix_time": f"{hour:02}:{minute:02}:{second:02}",
    }
    if speed < 127:
        result["speed_kmh"] = speed * 1.852
        result["measurements"] = [{"name": "speed", "value": speed, "unit": "kn"}]
    if len(data) == 22:
        course = int.from_bytes(data[12:14]) & 511
        if course < 360:
            result["course_deg"] = course
    return result


def _lip(data):
    service, elapsed, lon, lat, error, speed, direction, reason, address = _bits(
        data, [4, 2, 25, 24, 3, 7, 4, 3, 8]
    )
    result = {"type": "single block", "service_type": service}
    if service or reason:
        return result
    result.update(
        elapsed_code=elapsed,
        error_code=error,
        velocity_code=speed,
        direction_code=direction,
        source_hash=address,
    )
    if error != 7:
        result.update(
            position_format="dmr-lip",
            latitude=((lat ^ 0x800000) - 0x800000) * 180 / 2**24,
            longitude=((lon ^ 0x1000000) - 0x1000000) * 360 / 2**25,
        )
    return result


def _text(data, nbits, fmt):
    if fmt in (1, 2):
        size = 4 if fmt == 1 else 7
        if nbits % size:
            return {}
        codes = bytes(_bits(data, [size] * (nbits // size)))
        if fmt == 1:
            if any(v > 9 for v in codes):
                return {}
            return {"text": "".join(map(str, codes))}
        return {"text": codes.decode("ascii")}
    if nbits % 8 or not 3 <= fmt <= 24:
        return {}
    if fmt < 18:
        codec = f"iso8859-{fmt - 2 if fmt < 14 else fmt - 1}"
    else:
        codec = ("utf-8", "utf-16", "utf-16-be", "utf-16-le", "utf-32", "utf-32-be", "utf-32-le")[
            fmt - 18
        ]
    try:
        return {"text": data[: nbits // 8].decode(codec)}
    except UnicodeError:
        return {}


def _compressed(data):
    """ETSI TS 102 361-3 table 7.14. Network indices need local configuration."""
    if len(data) < 5:
        return {}
    result = {
        "ip_id": int.from_bytes(data[:2]),
        "source_network": data[2] >> 4,
        "destination_network": data[2] & 15,
        "compression": (data[3] >> 7) * 2 + (data[4] >> 7),
    }
    if result["compression"]:
        return result
    offset = 5
    for name, index in (("source", data[3]), ("destination", data[4])):
        result[name + "_port_id"] = index
        if not index:
            if len(data) < offset + 2:
                return result
            result[name + "_port"] = int.from_bytes(data[offset : offset + 2])
            offset += 2
        elif index in (1, 2):
            result[name + "_port"] = 5015 + index
    result.update(_application(result.get("destination_port"), data[offset:]))
    return result


def _application(port, data):
    """Parse bounded clear UDP services. Leave unknown extensions uninterpreted."""
    if port == 5016:
        return _text(data, len(data) * 8, 20)
    if port == 5007 and len(data) >= 9 and len(data) == 9 + 2 * data[0]:
        return {"application": "Vertex text", **_text(data[9:], data[0] * 16, 21)}
    if (
        port == 4007
        and len(data) >= 4
        and data[:4].isdigit()
        and int(data[:4]) * 2 == len(data) - 4
    ):
        return {"application": "TMS", **_text(data[4:], (len(data) - 4) * 8, 21)}
    if port not in (4005, 4007) or len(data) < 3 or int.from_bytes(data[:2]) != len(data) - 2:
        return {}
    flag = data[2]
    if port == 4005:
        action = {
            0: "device registration",
            1: "device deregistration",
            4: "presence query",
            5: "user registration",
            6: "user deregistration",
            7: "user registration acknowledgement",
            15: "registration acknowledgement",
        }
        return {
            "application": "ARS",
            "action": action.get(flag & 15, "unknown"),
            "pdu_type": flag & 15,
            "extension": bool(flag & 128),
            "acknowledgement": bool(flag & 64),
            "priority": bool(flag & 32),
            "control": bool(flag & 16),
        }
    result = {
        "application": "TMS",
        "message_type": flag & 15,
        "acknowledgement": bool(flag & 64),
        "flags": flag,
    }
    if len(data) < 4 or flag & 15 or data[3] != 0:
        return result
    at = 4
    if flag & 128:
        if len(data) <= at:
            return result
        result["sequence"] = data[at] & 127
        at += 1
        if data[at - 1] & 128:
            if len(data) <= at or data[at] & 128:
                return result
            result["encoding"] = data[at]
            at += 1
    if len(data) > at:
        result.update(_text(data[at:], (len(data) - at) * 8, 21))
    return result


def _payload(header, pdu):
    from airsweeper.listen.positions import _lrrp, packet_crc

    fmt = header["packet_format"]
    if fmt == 0:
        if binascii.crc_hqx(pdu[:-2], 0) ^ 65535 != int.from_bytes(pdu[-2:]):
            return None
        data = pdu[:-2]
    else:
        if not packet_crc(pdu):
            return None
        data = pdu[:-4]
    nbits = len(data) * 8 - header["padding_bits"]
    if nbits < 0:
        return None
    data = data[: (nbits + 7) // 8]
    result = {"message_check": "CRC-16" if fmt == 0 else "CRC-32", "payload_bits": nbits}
    if fmt == 0:
        kind = header["udt_format"]
        if kind == 5:
            if len(data) not in (10, 22) or header["padding_bits"] or data[0] & 128:
                return {"protected": True}
            result.update(_nmea(data))
        elif kind not in (0, 1, 2, 3, 4, 6, 7, 10):
            return {"protected": True}
        elif kind in (2, 3, 4, 7):
            # UDT counts only whole padding nibbles (part 4 table B.4).
            if kind == 3:
                nbits -= nbits % 7
                result["payload_bits"] = nbits
            result.update(_text(data, nbits, {2: 1, 3: 2, 4: 3, 7: 20}[kind]))
        elif kind == 6 and len(data) in (10, 22):
            from ipaddress import ip_address

            result["ip_address"] = str(ip_address(data[:-6]))
        elif kind in (1, 10) and nbits >= 32:
            result["one_key"] = bool(data[0] & 1)
            count = 1 if kind == 10 else (nbits - 8) // 24
            result["addresses"] = [addr for addr in _bits(data[1:], [24] * count) if addr]
            if kind == 10:
                result.update(_text(data[4:], nbits - 32, 20))
    elif fmt == 13:
        result.update(_text(data, nbits, header["defined_format"]))
    elif fmt in (2, 3) and header["sap"] == 3:
        result.update(_compressed(data))
    elif fmt in (2, 3) and header["sap"] == 4 and len(data) >= 20 and data[0] >> 4 == 4:
        from ipaddress import IPv4Address

        ihl = (data[0] & 15) * 4
        total = int.from_bytes(data[2:4])
        if 20 <= ihl <= total <= len(data):
            if data[9] == 50:
                return {"protected": True, "ip_protocol": 50}
            result.update(
                ip_protocol=data[9],
                ip_header_bytes=ihl,
                ip_service=data[1],
                ip_id=int.from_bytes(data[4:6]),
                ip_flags=data[6] >> 5,
                ip_fragment_offset=int.from_bytes(data[6:8]) & 8191,
                ip_ttl=data[8],
                ip_checksum=int.from_bytes(data[10:12]),
                ip_options_hex=data[20:ihl].hex(),
                ip_source=str(IPv4Address(data[12:16])),
                ip_destination=str(IPv4Address(data[16:20])),
                ip_length=total,
            )
            if data[9] in (6, 17) and total >= ihl + 8 and int.from_bytes(data[6:8]) & 0x3FFF == 0:
                result.update(
                    source_port=int.from_bytes(data[ihl : ihl + 2]),
                    destination_port=int.from_bytes(data[ihl + 2 : ihl + 4]),
                )
                if data[9] == 6 and total >= ihl + 20:
                    tcp = data[ihl:total]
                    size = (tcp[12] >> 4) * 4
                    if 20 <= size <= len(tcp):
                        result.update(
                            tcp_sequence=int.from_bytes(tcp[4:8]),
                            tcp_acknowledgement=int.from_bytes(tcp[8:12]),
                            tcp_header_bytes=size,
                            tcp_flags=int.from_bytes(tcp[12:14]) & 511,
                            tcp_window=int.from_bytes(tcp[14:16]),
                            tcp_checksum=int.from_bytes(tcp[16:18]),
                            tcp_urgent=int.from_bytes(tcp[18:20]),
                            tcp_options_hex=tcp[20:size].hex(),
                        )
                if data[9] == 17:
                    length = int.from_bytes(data[ihl + 4 : ihl + 6])
                    if not 8 <= length == total - ihl:
                        return result
                    result.update(
                        udp_length=length, udp_checksum=int.from_bytes(data[ihl + 6 : ihl + 8])
                    )
                    result.update(_application(result["destination_port"], data[ihl + 8 : total]))
                if (
                    ihl == 20
                    and data[9] == 17
                    and result["destination_port"] == 4001
                    and (fix := _lrrp(pdu))
                ):
                    result.update(
                        position_format=fix.protocol,
                        latitude=fix.latitude,
                        longitude=fix.longitude,
                    )
    return result


def _can_take_link(call, sample, link):
    # Allow two slot cycles for the vocoder's estimated WAV onset and end.
    margin = round(0.12 * RATE)
    if not call.sample - margin <= sample <= call.sample + round(call.seconds * RATE) + margin:
        return False
    return matches_identity(call, link)


def matches_identity(call, link):
    """Check every known identifier, including when locating an untimed WAV."""
    slot = link.get("slot")
    if call.slot and slot and call.slot != slot:
        return False
    colour = call.code.removeprefix("CC ")
    if colour.isdecimal() and link.get("colour") is not None and int(colour) != link["colour"]:
        return False
    identified = True
    for name, value in (("source", call.source), ("destination", call.talkgroup)):
        if value in ("", "0") or not link.get(name):
            identified = False
        elif value != str(link[name]):
            return False
    return identified or bool(call.slot and slot)


def _voice_metadata(call, links):
    from dataclasses import replace

    if call.encrypted or any(
        link["type"] == "privacy header" or link["protected"] for link in links
    ):
        call = replace(call, encrypted=True, wav=None)
    colour = call.code.removeprefix("CC ")
    extra = {"colour": int(colour) if colour.isdecimal() else None, "group": None}
    matches = {
        (
            call.slot or link["slot"],
            link["colour"],
            link["source"],
            link["destination"],
            link["group"],
        ): link
        for link in links
        if link["type"] != "privacy header"
    }
    if not matches and links:
        codes = {link["colour"] for link in links if link.get("colour") is not None}
        if len(codes) == 1:
            extra["colour"] = codes.pop()
            call = replace(call, code=call.code or f"CC {extra['colour']:02d}")
        groups = {link["destination"]: link for link in links if link.get("destination")}
        if len(groups) == 1:
            dst, header = groups.popitem()
            call = replace(call, talkgroup=str(dst))
            extra.update(group=header.get("group"), parties=header.get("parties", []))
    if len(matches) != 1:
        return call, extra
    link = next(iter(matches.values()))
    extra.update({k: link[k] for k in ("colour", "group", "parties")})
    return replace(
        call,
        encrypted=bool(call.encrypted),
        source=str(link["source"]),
        talkgroup=str(link["destination"]),
        slot=call.slot or link["slot"],
        code=call.code or f"CC {link['colour']:02d}",
    ), extra


def voice_calls(decoded, rows, tx, privacy=()):
    """Assign each checked indication to at most one call on the recording clock."""
    from airsweeper.listen.decoder import Call

    assigned = [[] for _ in decoded]
    separate = []

    def assign(delay, link, candidates):
        sample = round(delay * RATE)
        if not tx.first <= sample < tx.stop:
            return
        owners = [
            i
            for i, call in enumerate(candidates)
            if call.basis != "range" and _can_take_link(call, sample, link)
        ]
        if len(owners) == 1:
            assigned[owners[0]].append(link)
        elif link["type"] == "privacy header" or link["protected"]:
            # Only the burst is timed. Do not give it the whole carrier's duration
            # or let this metadata row compete with the WAVs for later links.
            seconds = min(0.0275, (tx.stop - sample) / RATE)
            code = f"CC {link['colour']:02d}" if link.get("colour") is not None else ""
            event = Call(
                None, sample, seconds, link["slot"], code=code, encrypted=True, basis="link"
            )
            separate.append(_voice_metadata(event, [link]))

    # A checked clear link can supply a missing colour or destination.
    # Use it before testing any encrypted indication, in either arrival order.
    protected = []
    for delay, check, link in rows:
        if not check or link["type"] not in (
            "voice link header",
            "voice link terminator",
            "privacy header",
        ):
            continue
        if link["type"] == "privacy header" or link["protected"]:
            protected.append((delay, link))
        else:
            assign(delay, link, decoded)
    protected.extend(privacy)
    if protected:
        candidates = [
            _voice_metadata(call, links)[0] for call, links in zip(decoded, assigned, strict=True)
        ]
        for delay, link in protected:
            assign(delay, link, candidates)
    return [
        _voice_metadata(call, links) for call, links in zip(decoded, assigned, strict=True)
    ] + separate
