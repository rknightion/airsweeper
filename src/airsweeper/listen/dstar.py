"""JARL D-STAR DV radio headers and G4KLX's The Format of D-Star Slow Data."""

import re
from collections.abc import Iterator
from datetime import UTC, timedelta

import numpy as np

from airsweeper.detectors import fourfsk as radio
from airsweeper.detectors import hdlc
from airsweeper.listen import Batch
from airsweeper.listen.bank import IQ, RATE
from airsweeper.listen.positions import _aprs
from airsweeper.listen.recordings import Cut
from airsweeper.listen.sync import receive
from airsweeper.listen_store import POSITION_CHECKS


def _header(raw: bytes) -> dict:
    fields: dict = {
        "type": "header",
        "flags_hex": raw[:3].hex(),
        "frame_hex": raw.hex(),
        "parties": [],
        "data": bool(raw[0] & 128),
        "repeater": bool(raw[0] & 64),
        "interrupted": bool(raw[0] & 32),
        "control": bool(raw[0] & 16),
        "urgent": bool(raw[0] & 8),
        "repeater_control": raw[0] & 7,
    }
    for i, label in enumerate(("repeater2", "repeater1", "destination", "source", "suffix")):
        text = raw[3 + i * 8 : min(11 + i * 8, 39)]
        if text.strip() and all(32 <= n < 127 for n in text):
            value = text.decode("ascii").strip()
            fields[label] = value
            if label != "suffix":
                fields["parties"].append({"scheme": "callsign", "value": value, "role": label})
    return fields


def _slow(symbols: radio.Symbols, hit: radio.Hit) -> Iterator[bytes]:
    for i in range(1, 21, 2):
        pair = bytearray()
        for n in (i, i + 1):
            levels = symbols.read(hit, 96 * n, 24)
            if levels is None:
                return
            chunk = np.packbits(levels > 0, bitorder="little").tobytes()
            pair.extend(x ^ y for x, y in zip(chunk, b"\x70\x4f\x93", strict=True))
        yield bytes(pair)


def _dprs(data: bytes) -> Iterator[dict]:
    for match in re.finditer(rb"\$\$CRC([0-9A-Fa-f]{4}),([ -~]+)\r", data):
        body = match[2]
        if not hdlc.check_passes(body + b"\r" + int(match[1], 16).to_bytes(2, "little")):
            continue
        route, _, info = body.partition(b":")
        src, sep, dest = route.partition(b">")
        if not sep or not src or not dest:
            continue
        fields: dict = {
            "type": "dprs",
            "text": body.decode(),
            "frame_hex": match[0].hex(),
            "parties": [
                {"scheme": "callsign", "role": "source", "value": src.decode()},
                {
                    "scheme": "callsign",
                    "role": "destination",
                    "value": dest.split(b",")[0].decode(),
                },
            ],
        }
        if fix := _aprs(info, "dstar-dprs"):
            fields.update(latitude=fix.latitude, longitude=fix.longitude)
        yield fields


def _coordinate(raw: str, side: str, axis: str) -> float:
    digits = 2 if axis == "NS" else 3
    if not re.fullmatch(rf"[0-9]{{{digits + 2}}}(?:\.[0-9]+)?", raw) or side not in tuple(axis):
        raise ValueError
    minutes = float(raw[digits:])
    value = int(raw[:digits]) + minutes / 60
    if minutes >= 60 or value > (90 if axis == "NS" else 180):
        raise ValueError
    return -value if side == axis[1] else value


def _nmea(data: bytes) -> Iterator[dict]:
    # GPSD NMEA 0183 reference, GGA and RMC. A void fix is still a message.
    for match in re.finditer(
        rb"\$([A-Z]{2}(?:GGA|RMC),[A-Za-z0-9.,+-]{1,75})\*([0-9a-fA-F]{2})\r", data
    ):
        checksum = 0
        for octet in match[1]:
            checksum ^= octet
        if checksum != int(match[2], 16):
            continue
        parts = match[1].decode().split(",")
        gga = parts[0].endswith("GGA")
        if len(parts) not in ((15,) if gga else (12, 13, 14)):
            continue
        names = (
            "time lat ns lon ew quality satellites hdop altitude altitude_unit geoid geoid_unit age station"
            if gga
            else "time status lat ns lon ew knots course date variation direction mode navigation"
        )
        values = dict(zip(names.split(), parts[1:], strict=False))
        fields: dict = {
            "type": "nmea",
            "sentence": parts[0],
            "fields": values,
            "frame_hex": match[0].hex(),
            "measurements": [],
        }
        valid = (
            values["quality"] in tuple("12345")
            if gga
            else values["status"] == "A" and values.get("mode") not in ("N", "S")
        )
        if valid:
            try:
                lat = _coordinate(values["lat"], values["ns"], "NS")
                lon = _coordinate(values["lon"], values["ew"], "EW")
            except ValueError:
                pass
            else:
                fields.update(latitude=lat, longitude=lon)
        for key, unit in (
            ("altitude", "m"),
            ("geoid", "m"),
            ("age", "s"),
            ("knots", "kn"),
            ("course", "deg"),
            ("variation", "deg"),
        ):
            raw = values.get(key, "")
            if values.get(key + "_unit", "M") == "M" and re.fullmatch(
                r"-?[0-9]+(?:\.[0-9]+)?", raw
            ):
                fields["measurements"].append({"name": key, "unit": unit, "value": float(raw)})
        yield fields


def frames(iq: IQ) -> Iterator[tuple[int, dict]]:
    wave = radio.DSTAR
    gps = b""
    previous = -RATE
    prior_text = b""
    for start in range(0, len(iq), 4 * RATE):
        base = max(0, start - RATE // 4)
        part = iq[base : start + 4 * RATE + RATE // 2]
        if len(part) < RATE // 50:
            continue
        bank = receive(part)
        symbols = bank.symbols(wave)
        syncs = symbols.hits(radio.DSTAR_DATA, 0.92)
        for hit in syncs:
            sample = base + round(hit.at * RATE / wave.rate)
            if not start <= sample < start + 4 * RATE or abs(bank.centre + hit.centre) > 2500:
                continue
            # The 31 start symbols and 660 header symbols precede the first voice word.
            first = hit.at - 763 * wave.sps
            if first >= 0:
                pre = symbols.read(hit, -763, 31)
                if pre is not None and np.mean(np.sign(pre) == radio.DSTAR_START) > 0.9:
                    lead = radio.Hit(first, hit.inner, hit.centre, hit.match)
                    bits = radio._dstar_header(symbols, lead)
                    if bits is not None:
                        raw = np.packbits(bits, bitorder="little").tobytes()
                        yield sample - 7630, _header(raw)
                        gps = b""
            if abs(sample - previous - 20160) > 48:
                gps = b""
                prior_text = b""
            previous = sample
            header = b""
            text = b""
            for block in _slow(symbols, hit):
                kind, n = divmod(block[0], 16)
                if kind == 4 and n < 4 and n * 5 == len(text):
                    text += block[1:]
                if kind == 5 and 1 <= n <= 5:
                    header += block[1 : 1 + n]
                    if len(header) == 41 and hdlc.check_passes(header):
                        yield sample, {**_header(header), "type": "slow-header"}
                if kind == 3 and 1 <= n <= 5:
                    gps = (gps + block[1 : 1 + n])[-512:]
                    if b"\r" in gps:
                        yield from ((sample, item) for item in _dprs(gps))
                        yield from ((sample, item) for item in _nmea(gps))
                        gps = gps.rpartition(b"\r")[2]

            if (
                len(text) == 20
                and text == prior_text
                and all(32 <= b < 127 for b in text)
                and text.strip()
            ):
                yield (
                    sample,
                    {"type": "slow-text", "text": text.decode().rstrip(), "frame_hex": text.hex()},
                )
            prior_text = text


def read(iq: IQ, cut: Cut, hz: int) -> Batch:
    batch = Batch()
    for sample, fields in frames(iq):
        row = {
            "utc": (cut.start.astimezone(UTC) + timedelta(seconds=sample / RATE)).isoformat(),
            "frequency_hz": hz,
            "sample_offset": cut.first + round(sample * cut.rate / RATE),
            "decoder": "dstar",
            "decoder_version": "2",
        }
        position_format = "dstar-nmea" if fields["type"] == "nmea" else "dstar-dprs"
        if "latitude" in fields and position_format in POSITION_CHECKS:
            values = {m["name"]: m["value"] for m in fields.get("measurements", [])}
            extra = {}
            if "altitude" in values:
                extra["altitude"] = values["altitude"]
            if "knots" in values and values["knots"] >= 0:
                extra["speed"] = 1.852 * values["knots"]
            if "course" in values and 0 <= values["course"] < 360:
                extra["course"] = values["course"]
            batch.positions.append(
                dict(
                    row,
                    format=position_format,
                    latitude=fields["latitude"],
                    longitude=fields["longitude"],
                    **extra,
                )
            )
        batch.messages.append(
            dict(
                row,
                mode="dstar",
                check={
                    "nmea": "NMEA XOR",
                    "dprs": "D-PRS CRC16",
                    "slow-text": "matching consecutive slow text",
                }.get(fields["type"], "D-STAR header CRC16"),
                passed=True,
                decoded=fields,
            )
        )
    return batch
