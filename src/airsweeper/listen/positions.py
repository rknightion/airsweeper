"""Checked location reports only. APRS 1.2, D-PRS, M17 2.2, ETSI TS 102 361-1 and YSF.

Never treat a line of decimal coordinates or a decoder's location log as a passed check.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
from scipy.signal import firwin

from airsweeper.detectors import fourfsk as radio
from airsweeper.detectors import hdlc
from airsweeper.detectors.fourfsk import crc16
from airsweeper.listen.bank import IQ, RATE


@dataclass(frozen=True)
class Fix:
    protocol: str
    latitude: float
    longitude: float
    sample: int = 0
    window: float | None = None


def _aprs(data: bytes, protocol: str, sample: int = 0) -> Fix | None:
    match = re.match(
        rb"(?:[!=]|[/@]\d{6}[zh/])(\d{2})([0-5]\d\.\d\d)([NS]).(\d{3})([0-5]\d\.\d\d)([EW]).", data
    )
    if not match:
        return None
    degrees, minutes, ns, other, rest, ew = match.groups()
    lat = (int(degrees) + float(minutes) / 60) * (-1 if ns == b"S" else 1)
    lon = (int(other) + float(rest) / 60) * (-1 if ew == b"W" else 1)
    if abs(lat) > 90 or abs(lon) > 180:
        return None
    return Fix(protocol, lat, lon, sample)


# The file bank tapers from 8.5 to 10.5 kHz. An array may still contain
# wideband noise in the gaps, which dominates the FM discriminator. Centre
# the odd filter on each sample so it cannot move the reported packet time.
_APRS_TAPS = firwin(41, 9500, fs=RATE).astype(np.float32)


def aprs(iq: IQ) -> Iterator[Fix]:
    """Bell 202, using the same AX.25 flag, stuffing, FCS and address checks as the detector."""
    seen: dict[bytes, list[int]] = {}
    for first in range(0, iq.size, 5 * RATE):
        # Keep every reception in the overlap between adjacent windows.
        seen = {
            data: [n for n in times if n >= first - RATE // 20]
            for data, times in seen.items()
            if max(times) >= first - RATE // 20
        }
        block = iq[first : first + 8 * RATE]
        if block.size < RATE // 10:
            continue
        block = np.convolve(block, _APRS_TAPS, mode="same")
        hz = np.angle(block[1:] * block[:-1].conj()) * np.float32(RATE / (2 * np.pi))
        audio = hdlc.tones(np.clip(hz, -8000, 8000), RATE, 1200, 2200, 1200)
        if audio is None:
            continue
        for bits in hdlc.slices(audio, [(0, audio.size)], RATE / 1200):
            for at, _, data in hdlc.frames(bits, 17, 400):
                sample = first + at * (RATE // 1200)
                packet = hdlc.parse_ax25(data)
                if (
                    not packet
                    or not packet.aprs
                    or any(abs(n - sample) < RATE // 20 for n in seen.get(data, ()))
                ):
                    continue
                if fix := _aprs(packet.info, "aprs", sample):
                    seen.setdefault(data, []).append(sample)
                    yield fix


def _m17(frame: bytes) -> Fix | None:
    if len(frame) != 30 or crc16(np.unpackbits(np.frombuffer(frame, np.uint8)), 0x5935, 0xFFFF):
        return None
    # Unencrypted GNSS META, with the position validity bit set.
    if frame[13] & 0x78 != 0x20 or not frame[15] & 0x80:
        return None
    lat = int.from_bytes(frame[17:20], signed=True) * 90 / 8388607
    lon = int.from_bytes(frame[20:23], signed=True) * 180 / 8388607
    if abs(lat) <= 90 and abs(lon) <= 180:
        return Fix("m17", lat, lon)
    return None


def packet_crc(pdu: bytes) -> bool:
    if len(pdu) < 4 or len(pdu) % 2:
        return False
    # DMR packet CRC-32: least significant octet of each 16-bit word first.
    crc = 0
    for index in range(len(pdu) - 4):
        crc ^= pdu[index ^ 1] << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
    return crc == int.from_bytes(pdu[-4:], "little")


def _lrrp(pdu: bytes) -> Fix | None:
    if len(pdu) < 18 or not packet_crc(pdu):
        return None
    data = pdu[:-4]
    if data[:1] == b"E" and data[9] == 17 and int.from_bytes(data[22:24]) == 4001:
        data = data[28:]
    elif data[4] == 0x11:
        data = data[7:]
    else:
        return None
    if len(data) < 2 or data[0] not in (7, 13) or data[1] > len(data) - 2:
        return None
    fields = data[2 : 2 + data[1]]
    # Only known field boundaries. A random token inside another field is not a fix.
    if fields[:1] == b"\x22" and len(fields) >= 2:
        fields = fields[2 + fields[1] :]
    if fields[:1] == b"\x23":
        fields = fields[2:]
    if fields[:1] in (b"4", b"5"):
        fields = fields[6:]
    if len(fields) < 9 or fields[0] not in (0x51, 0x54, 0x55, 0x66, 0x69, 0x6A):
        return None
    lat = int.from_bytes(fields[1:5]) * 180 / 2**32
    if lat > 90:
        lat = 90 - lat
    lon = int.from_bytes(fields[5:9], signed=True) * 360 / 2**32
    return Fix("dmr-lrrp", lat, lon)


def _ysf(data: bytes) -> Fix | None:
    """Short and long GPS reports in YSF V/D channels, with the report checksum."""
    end = data.rfind(b"\x03")
    if end < 14 or end + 1 >= len(data) or sum(data[: end + 1]) % 256 != data[end + 1]:
        return None
    if data[1:3] not in (b'"b', b"Gd") or not re.fullmatch(rb"[0-9P-Y]{6}", data[5:11]):
        return None
    digits = int("".join(str(byte & 15) for byte in data[5:11]))
    deg, minutes = divmod(digits, 10000)
    if (
        deg >= 90
        or minutes >= 6000
        or not (38 <= data[11] <= 127 and 38 <= data[12] <= 97 and 28 <= data[13] <= 127)
    ):
        return None
    lat = (deg + minutes / 6000) * (1 if data[8] & 64 else -1)
    # Mic-E degree and minute offsets, shifted up ten in the YSF data channel.
    degree = data[11] - 28
    if data[9] & 64:
        degree += 100 if degree < 80 else 20 if degree < 90 else -90
    else:
        degree = data[11] - 28
    mins = (data[12] - 28) % 60
    lon = (degree + mins / 60 + (data[13] - 28) / 6000) * (-1 if data[10] & 64 else 1)
    return Fix("ysf", lat, lon)


def checked(mode: str, log: str) -> Iterator[Fix]:
    """Read the payload dumps from dsd-fme -Z. Reject partial records."""
    if mode == "m17":
        for match in re.finditer(r"LSF:\s*((?:\[[0-9A-F]{2}\]\s*){30})", log):
            if fix := _m17(bytes.fromhex("".join(re.findall(r"\[([0-9A-F]{2})\]", match[1])))):
                yield fix
    if mode == "dmr":
        for match in re.finditer(r"Multi Block PDU Message((?:\n  [0-9A-F]{2,24})+)", log):
            text = "".join(match[1].split())
            if len(text) % 2 == 0 and (fix := _lrrp(bytes.fromhex(text))):
                yield fix
    if mode == "dstar":
        for match in re.finditer(r"DATA: \$\$CRC([0-9A-Fa-f]{4}),([ -~]+)", log):
            body = match[2].encode("ascii")
            if hdlc.check_passes(body + b"\r" + int(match[1], 16).to_bytes(2, "little")) and (
                fix := _aprs(body.partition(b":")[2], "dstar-dprs")
            ):
                yield fix
    if mode == "ysf":
        parts = b""
        for match in re.finditer(r"DCH([12]): ((?:\[[0-9A-F]{2}\])+)", " ".join(log.splitlines())):
            frame = bytes.fromhex("".join(re.findall(r"\[([0-9A-F]{2})\]", match[2])))
            size = 20 if match[1] == "1" else 10
            if len(frame) != size + 2:
                parts = b""
                continue
            # Yaesu's PN9 sequence is applied after the channel CRC check on receive.
            pn = bytes.fromhex("93d751219c2f6cd0ef0ff83df1732094ed1e7cd8")
            raw = bytes(x ^ y for x, y in zip(frame[:-2], pn[:size], strict=True))
            if crc16(np.unpackbits(np.frombuffer(raw, np.uint8))) ^ 0xFFFF != int.from_bytes(
                frame[-2:]
            ):
                parts = b""
                continue
            if frame[1:3] in (b'"b', b"Gd"):
                parts = b""
            parts = (parts + frame[:-2])[-100:]
            if fix := _ysf(parts):
                yield fix
                parts = b""


def embedded(bank: radio.Bank) -> Iterator[Fix]:
    """ETSI TS 102 361-2 location LC. Require FEC, column parity and the five-bit check."""
    reading = radio.read_dmr(bank)
    if not reading or reading.private:
        return
    symbols = bank.symbols(radio.DMR)
    for hit in reading.hits:
        parts = []
        for index in range(1, 5):
            levels = symbols.read(hit, 288 * index, 24)
            if levels is None:
                break
            bits = radio.bits_of_levels(levels)
            parts.append(bits[8:40])
        if len(parts) != 4:
            continue
        control = radio._embedded_control(parts)
        if control is None or control[0] != 8 or control[1] != 0 or control[2] & 0xF0:
            continue
        payload = bytes(control.astype(np.uint8))
        lon = int.from_bytes(payload[2:6]) & 0x1FFFFFF
        if lon >= 1 << 24:
            lon -= 1 << 25
        lat = int.from_bytes(payload[6:], signed=True)
        yield Fix(
            "dmr-gps", lat * 180 / 2**24, lon * 360 / 2**25, round(hit.at * RATE / radio.DMR.rate)
        )
