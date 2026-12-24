"""Optional offline outputs. MPT1327 sections 3 and 5, ETSI TS 102 361-1/-4,
EN 13757-4, ITU-R M.584. No plain bytes from failed checks or protected control blocks.
"""

import binascii
import re
from collections.abc import Iterator

import numpy as np
from scipy import signal

from airsweeper.detectors.trunking import _mpt_passes

LAYOUT = {
    "telemetry_4fsk": "HDLC octets LSB first, final two octets X.25 FCS",
    "fhss_865": "58 data, 2 CRC-16/ARC little-endian. Four unchecked leading octets omitted",
    "e9ca_868": "unwhitened length, body, CRC-16 big-endian",
    "si443x_packet": "post-sync body, final 2 CRC-16 big-endian",
    "paired_434": "length, body, CRC-16 little-endian",
    "paired_868": "11 data, trailing sum8",
    "wize_ld1200": "LDPC blocks joined, final CRC-8",
    "sensor_433916_crc8": "7 data, CRC-8. Three unchecked leading octets omitted",
    "gb_sun_fsk": "unwhitened PSDU including KERMIT FCS, LSB first",
    "cc_packet_76k": "unwhitened length, body and CRC-16/CMS",
    "v23_kermit": "data and KERMIT FCS little-endian, unprotected start omitted",
    "mbus_2400": "format A link block and CRC, full body only when all blocks pass",
    "wmbus": "format B link frame with CRCs",
    "zwave_r2": "home, source, flags, length, destination, body, XOR",
    "ramses2": "header, addresses, parameters, opcode, length, body, sum",
}


def fields(mode: str, item: dict) -> dict:
    result = dict(item)
    if "frame_hex" not in result:
        return result
    b = bytes.fromhex(result["frame_hex"])
    result["layout"] = LAYOUT[mode]
    if mode == "ramses2":
        n = 1 + 3 * (3, 1, 2, 2)[b[0] >> 2 & 3]
        p = n + (b[0] & 3).bit_count()
        result.update(
            addresses=[b[i : i + 3].hex() for i in range(1, n, 3)],
            parameters=b[n:p].hex(),
            opcode=b[p : p + 2].hex(),
            body_length=b[p + 2],
            body_hex=b[p + 3 : -1].hex(),
        )
    elif mode == "si443x_packet" and len(b) >= 7 and b[4] == len(b) - 7:
        result.update(header_hex=b[:4].hex(), body_length=b[4], body_hex=b[5:-2].hex())
    elif mode in ("wmbus", "mbus_2400"):
        result.update(
            length=b[0],
            control=b[1],
            manufacturer=int.from_bytes(b[2:4], "little"),
            address=b[4:8][::-1].hex(),
            version=b[8],
            medium=b[9],
        )
        i = 10 if mode == "wmbus" else 12
        if len(b) > i + 2:
            result["ci"] = b[i]
    elif mode == "zwave_r2":
        result.update(home=b[:4].hex(), source=b[4], flags=b[5:7].hex(), destination=b[8])
    return result


def page(line: str) -> dict:
    if match := re.fullmatch(
        r"POCSAG(\d+):\s+Address:\s*(\d+)\s+Function:\s*(\d+)\s*(?:(\w+):\s*)?(.*)", line
    ):
        return {
            "speed": int(match[1]),
            "address": int(match[2]),
            "function": int(match[3]),
            "type": match[4],
            "text": match[5],
        }
    if match := re.search(
        r"\b(1600|3200|6400)/(\d)\b(.*?)[| ](ALN|NUM|TON|BIN|HEX|SPN|INS|SIN|NNM|UNK)[| ](.*)", line
    ):
        return {
            "speed": int(match[1]),
            "levels": int(match[2]),
            "routing": match[3].strip(" |"),
            "type": match[4],
            "text": match[5],
        }
    return {"text": line}


def mpt_word(word: int, traffic: bool) -> dict | None:
    if not _mpt_passes(word):
        return None
    d = word >> 16
    row = {
        "frame_hex": word.to_bytes(8, "big").hex(),
        "layout": "48 information bits, BCH15 and even parity",
        "variant": "traffic" if traffic else "control",
    }
    if d >> 47 == 0:
        row.update(type="data", data=d & ((1 << 47) - 1))
    elif d >> 26 & 1 == 0:
        row.update(
            type="GTC",
            prefix=d >> 40 & 127,
            ident1=d >> 27 & 8191,
            data_call=bool(d >> 25 & 1),
            channel=d >> 15 & 1023,
            ident2=d >> 2 & 8191,
            n=d & 3,
        )
    else:
        category = d >> 23 & 7
        row.update(type="address", parameters=d >> 27 & 0xFFFFF, category=category)
        if category == 0:
            row.update(
                type=("aloha", "acknowledgement", "request or ahoy", "miscellaneous")[d >> 21 & 3],
                function=d >> 18 & 7,
                arguments=d & 0x3FFFF,
            )
        else:
            row["arguments"] = d & 0x7FFFFF
    return row


def mpt(iq: np.ndarray, fs: int) -> Iterator[tuple[float, dict]]:
    if len(iq) < fs / 16:
        return
    z = signal.resample_poly(iq, 12000, fs)
    fm = np.angle(z[1:] * z[:-1].conj())
    fm -= fm.mean()
    t = np.arange(10) / 12000
    one, zero = [
        abs(np.convolve(fm, np.exp(2j * np.pi * f * t).astype("c8"), "same")) for f in (1200, 1800)
    ]
    hard = (one > zero).astype("u1")
    sync = np.unpackbits(np.array([0xC4, 0xD7], "u1"))
    hits = []
    for phase in range(10):
        bits = hard[phase::10].tobytes()
        for traffic, pat in ((False, sync), (True, 1 - sync)):
            for match in re.finditer(pat.tobytes(), bits):
                i = match.start() * 10 + phase
                if i + 790 >= len(hard):
                    continue
                word = int.from_bytes(np.packbits(hard[i + 160 : i + 800 : 10]), "big")
                row = mpt_word(word, traffic)
                if row:
                    conf = float(np.mean(abs(one[i : i + 800 : 10] - zero[i : i + 800 : 10])))
                    hits.append((i, conf, row))
    hits.sort(key=lambda v: v[0])
    last = -10
    for j, (i, _, _) in enumerate(hits):
        if i - last < 10:
            continue
        last = i
        at, _, result = max((v for v in hits[j : j + 10] if v[0] < i + 10), key=lambda v: v[1])
        yield at / 12000, result


def dmr(dibits: np.ndarray, kind: int) -> dict | None:
    """ETSI TS 102 361-1 systematic BPTC bits after slot type verification."""
    if kind not in (3, 4, 6) or len(dibits) != 98:
        return None
    air = np.unpackbits(dibits[:, None], axis=1)[:, -2:].ravel()
    v = air[np.arange(196) * 181 % 196]
    data = np.packbits(np.r_[v[4:12], v[16:136].reshape(8, 15)[:, :11].ravel()]).tobytes()
    mask = {3: 0xA5A5, 4: 0xAAAA, 6: 0xCCCC}[kind]
    if binascii.crc_hqx(data[:10], 0) ^ 0xFFFF ^ mask != int.from_bytes(data[10:], "big"):
        return None
    result = {
        "frame_hex": data.hex(),
        "layout": "80 information bits, masked CRC-16",
        "slot_type": kind,
    }
    if kind == 6:
        fmt = data[0] & 15
        if fmt not in (2, 3):
            return None
        result.update(
            type="packet header",
            group=bool(data[0] & 128),
            response=bool(data[0] & 64),
            packet_format=fmt,
            sap=data[1] >> 4,
            destination=int.from_bytes(data[2:5], "big"),
            source=int.from_bytes(data[5:8], "big"),
            blocks=data[8] & 127,
        )
    elif data[0] & 64:
        return None
    else:
        op = data[0] & 63
        result.update(
            type="CSBK" if kind == 3 else "MBC header",
            opcode=op,
            feature_set=data[1],
            last=bool(data[0] & 128),
        )
        if kind == 3 and data[1] == 0 and op in (48, 49, 50, 53):
            result.update(
                channel=int.from_bytes(data[2:4], "big") >> 4,
                slot=1 + (data[3] >> 3 & 1),
                destination=int.from_bytes(data[4:7], "big"),
                source=int.from_bytes(data[7:10], "big"),
            )
    return result


def am_channel(x: np.ndarray, fs: int) -> np.ndarray:
    """Limit complex IQ before AM detection, so adjacent carriers cannot self-demodulate."""
    return signal.oaconvolve(x, signal.firwin(151, 5700, fs=fs).astype("f4"), "same")


def narrow(iq: np.ndarray, rate: int, mode: str) -> Iterator[tuple[float, str, dict]]:
    """Return only checked frames. Bound working memory on long recordings."""
    from airsweeper.detectors import telemetry

    for start in range(0, len(iq), 4 * rate):
        before = min(start, rate // 2)
        x = iq[start - before : start + 6 * rate]
        if x.size < rate // 16:
            continue
        if mode == "mpt":
            for when, item in mpt(x, rate):
                if before / rate <= when < 4 + before / rate:
                    yield when + (start - before) / rate, "MPT BCH and parity", item
        elif mode == "telemetry-4fsk":
            track = telemetry._discriminator(x, rate, 4500)
            frames = sorted(
                hit
                for symbols, positions in telemetry._decisions(track, rate)
                for hit in telemetry._frames(symbols, positions)
            )
            last = -rate
            for sample, body in frames:
                if not before <= sample < before + 4 * rate or sample - last < rate * 0.001:
                    continue
                last = sample
                yield (
                    (sample + start - before) / rate,
                    "X.25 FCS",
                    {
                        "type": "HDLC",
                        "frame_hex": body.hex(),
                        "layout": "unstuffed octets, LSB first, flags and FCS removed",
                    },
                )
