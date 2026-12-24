"""Private EN 13757-4 link data, Wize LD1200 and SUN-FSK physical headers."""

import math
import struct

import numpy as np
from scipy import signal

from airsweeper import listen_knx, listen_sun
from airsweeper.detectors import srd, telemetry
from airsweeper.listen_srd import bursts, frames

NAME = "listen_meters"
VERSION = 4
MODES = ("mbus-2400", "mbus-n-b", "wmbus", "knx-rf", "wize-ld1200", "zigbee-subghz")


# M-Bus variable data structure, https://m-bus.com/documentation-wired/08-appendix
_UNITS = (
    ("energy", "Wh", -3),
    ("energy", "J", 0),
    ("volume", "m³", -6),
    ("mass", "kg", -3),
    None,
    ("power", "W", -3),
    ("power", "J/h", 0),
    ("volume_flow", "m³/h", -6),
    ("volume_flow", "m³/min", -7),
    ("volume_flow", "m³/s", -9),
    ("mass_flow", "kg/h", -3),
)


def _unit(vif):
    if 32 <= vif < 40:
        return ("on_time" if vif < 36 else "operating_time", ("s", "min", "h", "d")[vif % 4], 0)
    if vif < 88:
        spec = _UNITS[vif // 8]
        if spec:
            return spec[0], spec[1], spec[2] + vif % 8
    if 88 <= vif < 108:
        return (
            (
                "flow_temperature",
                "return_temperature",
                "temperature_difference",
                "external_temperature",
                "pressure",
            )[(vif - 88) // 4],
            ("bar" if vif >= 104 else "K" if 96 <= vif < 100 else "°C"),
            vif % 4 - 3,
        )
    return None


def records(body):
    values = []
    readings = []
    pos = 0
    while pos < len(body):
        first = pos
        dif = body[pos]
        pos += 1
        if dif == 47:
            continue
        code = dif & 15
        if code == 15:
            break
        while body[pos - 1] & 128 and pos < len(body):
            pos += 1
        if pos == len(body):
            break
        marker = pos
        vif = body[pos]
        pos += 1
        while body[pos - 1] & 128 and pos < len(body):
            pos += 1
        if body[pos - 1] & 128 or vif & 127 == 124:
            break
        n = (0, 1, 2, 3, 4, 4, 6, 8, 0, 1, 2, 3, 4, 0, 6)[code]
        if code == 13:
            if pos == len(body) or body[pos] >= 192:
                break
            n = body[pos]
            pos += 1
        if pos + n > len(body):
            break
        data = body[pos : pos + n]
        entry = {
            "dif": body[first:marker].hex(),
            "vif": body[marker:pos].hex(),
            "data_hex": data.hex(),
            "function": dif >> 4 & 3,
        }
        values.append(entry)
        pos += n
        unit = _unit(vif)
        if not unit or not data or code == 13:
            continue
        if code == 5:
            value = struct.unpack("<f", data)[0]
            if not math.isfinite(value):
                continue
        elif code > 8:
            digits = data[::-1].hex()
            if not digits.isdecimal():
                continue
            value = int(digits)
        else:
            value = int.from_bytes(data, "little", signed=True)
        name, label, exponent = unit
        readings.append(
            {"name": f"{name}_{len(values)}", "unit": label, "value": value * 10**exponent}
        )
    return {"records": values, "measurements": readings}


def meter(b, layout):
    """A damaged A continuation must not invalidate, or extend, the checked link."""
    if len(b) < 12 or b[0] < 9:
        return None
    length = b[0]
    if layout == "B":
        b = b[: length + 1]
        if not srd._format_b_good(b):
            return None
        data = b[:128][:-2] + b[128:][:-2]
    else:
        if not srd._mbus_good(b[:12]):
            return None
        data = b[:10]
        for i in range(0, length - 9, 16):
            n = min(length - 9 - i, 16) + 2
            at = 12 + 18 * (i // 16)
            block = b[at : at + n]
            if len(block) != n or not srd._mbus_good(block):
                b = b[:12]
                data = b[:10]
                break
            data += block[:-2]
        else:
            b = b[: length + 1 + 2 * (1 + (length - 9 + 15) // 16)]
    if layout == "A" and data[2:4] == b"\xff\x03":
        return listen_knx.link(data)
    maker = int.from_bytes(data[2:4], "little")
    address = data[4:8][::-1].hex()
    result = {
        "layout": "EN 13757-4 format " + layout,
        "length": length,
        "control": b[1],
        "manufacturer": maker,
        "address": address,
        "version": b[8],
        "medium": b[9],
        "parties": [
            {"scheme": "wmbus", "value": f"{maker}/{address}/{b[8]}/{b[9]}", "role": "device"}
        ],
        "complete": len(data) > 10 or length == 9,
    }
    body = data[10:]
    if body:
        result["ci"] = body[0]
        if body[0] in (0x72, 0x7A):
            at = 9 if body[0] == 0x72 else 1
            if len(body) < at + 4:
                return None
            result.update(
                access=body[at],
                status=body[at + 1],
                configuration=int.from_bytes(body[at + 2 : at + 4], "little"),
                security_mode=body[at + 3] & 31,
            )
            if at == 9:
                result.update(
                    device=body[1:5][::-1].hex(),
                    device_manufacturer=int.from_bytes(body[5:7], "little"),
                    device_version=body[7],
                    device_medium=body[8],
                )
            if result["security_mode"]:
                result["type"] = "link and transport header only"
                return result
            body = body[at + 4 :]
        else:
            body = body[1:]
        result["body_hex"] = body.hex()
        if result["ci"] in (0x72, 0x7A, 0x78):
            result.update(records(body))
    result["frame_hex"] = b.hex()
    return result


_WIZE_WIDTH = 2050


def _wize_frames(iq, rate):
    for burst in bursts(iq, rate, "wize-ld1200"):
        if not 0.405 <= burst.seconds <= 0.53:
            continue
        candidates = (
            bits[at : at + telemetry.MASK.size]
            for bits in telemetry._sample(burst.iq, rate, _WIZE_WIDTH)
            for at in telemetry._match(bits, telemetry.CHANGES, 4)
        )
        for symbols in candidates:
            if data := telemetry._wize_data(symbols):
                yield burst.start_s, data
                break


def _wize(iq, rate):
    if rate <= 2 * _WIZE_WIDTH or len(iq) < 0.405 * rate:
        return
    # Keep existing onsets and off-centre packets. A neighbour or broadband
    # noise can extend the envelope, so also gate on the Wize passband.
    found = list(_wize_frames(iq, rate))
    taps = signal.firwin(129, _WIZE_WIDTH, fs=rate).astype(np.float32)
    narrow = signal.oaconvolve(iq, taps, mode="same")
    for start, data in _wize_frames(narrow, rate):
        # Two separate transmissions are at least one frame (405 ms) apart.
        if not any(data == prior and abs(start - at) < 0.2 for at, prior in found):
            found.append((start, data))
    yield from sorted(found)


def read(iq, rate, mode):
    if mode not in MODES:
        raise ValueError("unknown meter")
    if mode == "wize-ld1200":
        for delay, b in _wize(iq, rate):
            yield (
                delay,
                "LDPC and CRC-8",
                {
                    "length": b[0],
                    "layout": "length, joined LDPC data, CRC-8",
                    "frame_hex": b.hex(),
                    "body_hex": b[1:-1].hex(),
                },
            )
        return
    if mode == "zigbee-subghz":
        for burst in bursts(iq, rate, mode):
            spec = next(m for m in srd.MODES if m.type == mode)
            # Relative tuning. The detector checks offsets from a grid point.
            grid = srd.ZIGBEE_CHANNELS[0][0]
            for frame, baud in srd._sun_fsk(burst, rate, grid, spec):
                yield (
                    max(0.0, burst.start_s - burst.lead_s + frame.onset / baud),
                    "PSDU CRC-16/KERMIT",
                    {
                        "type": "SUN-FSK PHY header",
                        **listen_sun.header(frame.wire),
                        "symbol_rate": baud,
                        "psdu_bytes": frame.size,
                        "fcs_bytes": 2,
                        "whitened": True,
                        "coded": False,
                    },
                )
        return
    for delay, item in _links(iq, rate, "wmbus" if mode == "knx-rf" else mode):
        if mode == "knx-rf" and item.get("network") != "knx-rf":
            continue
        yield (
            delay,
            "EN 13757 CRC-16" if item["complete"] else "EN 13757 link CRC-16 only",
            item,
        )


def _links(iq, rate, mode):
    candidates = frames(iq, rate, mode)
    if mode == "wmbus":
        # Each clock and phase can see several transmissions in one burst.
        candidates = sorted(candidates, key=lambda row: row[0])
    latest = {}
    found = []
    for delay, frame, baud in candidates:
        layout = frame.layout if mode == "wmbus" else frame.mode
        item = meter(frame.wire, layout)
        if not item:
            continue
        if item.get("network") == "knx-rf" and frame.mode != "S":
            continue
        item.update(variant=frame.mode, symbol_rate=baud)
        if mode != "wmbus":
            yield delay, item
            continue
        # Two phases can recover the same link with different continuations.
        # Prefer full CRCs, keeping later repeats of the same packet separate.
        key = frame.mode, layout, frame.wire[:12]
        index = latest.get(key)
        if index is not None and delay - found[index][0] < 2 / baud:
            if item["complete"] and not found[index][1]["complete"]:
                found[index] = delay, item
        else:
            latest[key] = len(found)
            found.append((delay, item))
    yield from found
