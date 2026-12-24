"""M17 specification 2.2, link setup and packet mode, including appendix E."""

import contextlib
from collections.abc import Iterator
from datetime import UTC, timedelta

import numpy as np

from airsweeper.detectors import fourfsk as radio
from airsweeper.listen import Batch
from airsweeper.listen.bank import IQ, RATE
from airsweeper.listen.positions import _m17
from airsweeper.listen.recordings import Cut
from airsweeper.listen.sync import receive


def _callsign(address: bytes) -> str:
    value = int.from_bytes(address)
    if value == 0xFFFFFFFFFFFF:
        return "@ALL"
    if value >= 40**9:
        return ""
    text = ""
    while value:
        value, digit = divmod(value, 40)
        text += " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-/."[digit]
    return text


def _info(raw: bytes) -> dict:
    kind = int.from_bytes(raw[12:14])
    fields: dict = {
        "type": "link-setup",
        "frame_hex": raw.hex(),
        "stream": bool(kind & 1),
        "data_type": kind >> 1 & 3,
        "encryption_type": kind >> 3 & 3,
        "subtype": kind >> 5 & 3,
        "can": kind >> 7 & 15,
        "signed": bool(kind & 2048),
        "reserved": kind >> 12,
        "meta_hex": raw[14:28].hex(),
        "parties": [],
    }
    for label, addr in (("destination", raw[:6]), ("source", raw[6:12])):
        fields[label + "_hex"] = addr.hex()
        if name := _callsign(addr):
            fields[label] = name
            fields["parties"].append({"scheme": "callsign", "role": label, "value": name})
    if fix := _m17(raw):
        fields.update(latitude=fix.latitude, longitude=fix.longitude)
    return fields


def _decode(levels: np.ndarray, setup: bool) -> np.ndarray:
    order, mask = radio._m17_order()
    soft = (radio.soft_bits(levels) * (1 - 2 * mask))[order]
    keep = np.resize(
        np.array([1, *[1, 0, 1, 1] * 15] if setup else [1] * 7 + [0], bool), 488 if setup else 420
    )
    values = np.zeros(keep.size)
    values[keep] = soft
    return radio.viterbi(values.reshape(1, -1, 2), radio.K5, 4)[0, :-4]


def _packet(symbols: radio.Symbols, hit: radio.Hit) -> dict | None:
    parts = bytearray()
    for n in range(33):
        levels = symbols.read(hit, (n + 1) * 192, 192)
        if (
            levels is None
            or np.count_nonzero(np.sign(levels[:8]) != np.sign(radio.levels_of("75FF"))) > 1
        ):
            return None
        bits = _decode(levels[8:], False)
        count = int(radio.number(bits[201:206]))
        chunk = np.packbits(bits[:200]).tobytes()
        if not bits[200]:
            if count != n:
                return None
            parts.extend(chunk)
            continue
        if not 1 <= count <= 25:
            return None
        parts.extend(chunk[:count])
        if len(parts) < 3 or radio.crc16(
            np.unpackbits(np.frombuffer(parts, np.uint8)), 0x5935, 0xFFFF
        ):
            return None
        fields: dict = {
            "type": "packet",
            "frame_hex": parts.hex(),
            "packet_frames": n + 1,
            "last_bytes": count,
            "protocol_id": parts[0],
            "payload_hex": parts[1:-2].hex(),
        }
        if parts[0] == 5 and parts[-3] == 0:
            with contextlib.suppress(UnicodeDecodeError):
                fields["text"] = parts[1:-3].decode("utf-8")
        return fields
    return None


def frames(iq: IQ) -> Iterator[tuple[int, dict]]:
    wave = radio.M17
    for start in range(0, len(iq), 3 * RATE):
        base = max(0, start - RATE // 10)
        part = iq[base : start + 3 * RATE + 3 * RATE // 2]
        if len(part) < RATE // 25:
            continue
        bank = receive(part)
        symbols = bank.symbols(wave)
        for hit in symbols.hits(radio.levels_of("55F7"), 0.95):
            sample = base + round(hit.at * RATE / wave.rate)
            if not start <= sample < start + 3 * RATE or abs(bank.centre + hit.centre) > 2500:
                continue
            levels = symbols.read(hit, 8, 184)
            if levels is None:
                continue
            bits = _decode(levels, True)
            if radio.crc16(bits, 0x5935, 0xFFFF):
                continue
            # A short sync and CRC alone admit chance matches. Check the convolutional code too.
            padded = np.pad(bits, (4, 4))
            a = padded[4:] ^ padded[1:-3] ^ padded[:-4]
            b = padded[4:] ^ padded[3:-1] ^ padded[2:-2] ^ padded[:-4]
            sent = np.column_stack((a, b)).ravel()[
                np.resize(np.array([1, *[1, 0, 1, 1] * 15], bool), 488)
            ]
            order, mask = radio._m17_order()
            if np.count_nonzero(sent != (radio.bits_of_levels(levels) ^ mask)[order]) > 20:
                continue
            fields = _info(np.packbits(bits).tobytes())
            yield sample, fields
            if (
                not fields["stream"]
                and not fields["encryption_type"]
                and (packet := _packet(symbols, hit))
            ):
                yield sample + 1920, {**packet, "parties": fields["parties"], "can": fields["can"]}


def read(iq: IQ, cut: Cut, hz: int) -> Batch:
    batch = Batch()
    for sample, fields in frames(iq):
        row = {
            "utc": (cut.start.astimezone(UTC) + timedelta(seconds=sample / RATE)).isoformat(),
            "frequency_hz": hz,
            "sample_offset": cut.first + round(sample * cut.rate / RATE),
            "decoder": "m17",
            "decoder_version": "1",
        }
        if "latitude" in fields:
            batch.positions.append(
                dict(row, format="m17", latitude=fields["latitude"], longitude=fields["longitude"])
            )
        batch.messages.append(
            dict(
                row,
                mode="m17",
                check="LSF and packet CRC16" if fields["type"] == "packet" else "LSF CRC16",
                passed=True,
                decoded=fields,
            )
        )
    return batch
