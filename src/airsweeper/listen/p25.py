"""P25 phase 1 network identifiers and clear TSBKs, TIA-102.BAAA-A and TIA-102.AABC."""

from collections.abc import Iterator

import numpy as np

from airsweeper.detectors import fourfsk as radio
from airsweeper.detectors import trunking


def _fields(raw: bytes) -> dict:
    op = raw[0] & 63
    fields: dict = {
        "type": "tsbk",
        "last": bool(raw[0] & 128),
        "opcode": op,
        "manufacturer": raw[1],
        "frame_hex": raw.hex(),
        "body_hex": raw[2:10].hex(),
    }
    if raw[1]:
        return fields
    if op == 0:
        fields.update(
            service_options=raw[2],
            channel=int.from_bytes(raw[3:5]),
            talkgroup=int.from_bytes(raw[5:7]),
            source=int.from_bytes(raw[7:10]),
        )
    elif op == 0x3A:
        fields.update(
            lra=raw[2],
            flags=raw[3] >> 4,
            system=int.from_bytes(raw[3:5]) & 4095,
            rfss=raw[5],
            site=raw[6],
            channel=int.from_bytes(raw[7:9]),
            service_class=raw[9],
        )
    elif op == 0x3B:
        fields.update(
            lra=raw[2],
            wacn=int.from_bytes(raw[3:6]) >> 4,
            system=int.from_bytes(raw[5:7]) & 4095,
            channel=int.from_bytes(raw[7:9]),
            service_class=raw[9],
        )
    elif op == 0x3D:
        word = int.from_bytes(raw[2:6])
        spacing = (word & 1023) * 125
        offset = (word >> 10) & 511
        fields.update(
            identifier=word >> 28,
            measurements=[
                {"name": "bandwidth", "value": ((word >> 19) & 511) * 125, "unit": "Hz"},
                {
                    "name": "transmit_offset",
                    "value": (offset & 255) * 250000 * (1 if offset & 256 else -1),
                    "unit": "Hz",
                },
                {"name": "spacing", "value": spacing, "unit": "Hz"},
                {"name": "base_frequency", "value": int.from_bytes(raw[6:10]) * 5, "unit": "Hz"},
            ],
        )
    if "channel" in fields:
        fields.update(identifier=fields["channel"] >> 12, channel_number=fields["channel"] & 4095)
    return fields


def frames(bank: radio.Bank) -> Iterator[tuple[float, dict]]:
    reading = radio.read_p25(bank)
    if not reading or len(reading.units) < 2:
        return
    symbols = bank.symbols(radio.P25)
    for hit, unit in reading.units:
        levels = symbols.read(hit, 24, 33)
        if levels is None or abs(hit.centre + bank.centre) > 2500:
            continue
        raw = np.packbits(radio.bits_of_levels(np.delete(levels, 11))).tobytes()
        nid, errors = radio.network_code().nearest(int.from_bytes(raw))
        nac = nid >> 4
        yield (
            hit.at / radio.P25.rate,
            {
                "type": "nid",
                "nac": nac,
                "duid": unit,
                "corrected_bits": errors,
                "frame_hex": int(radio.network_code().words[nid]).to_bytes(8).hex(),
            },
        )
        if unit != radio.P25_CONTROL:
            continue
        for index in range(3):
            at, first = radio.data_symbols(56 + 98 * index, 98)
            levels = symbols.read(hit, first, int(at[-1]) + 1)
            if levels is None:
                break
            bits = trunking.trellis_decode(levels[at])
            if radio.crc16(bits[:80]) ^ 65535 != radio.number(bits[80:]):
                continue
            if not bits[1]:
                fields = _fields(np.packbits(bits).tobytes())
                fields.update(nac=nac, duid=unit, block_index=index)
                fields["parties"] = [
                    {"scheme": scheme, "role": role, "value": str(fields[k])}
                    for k, scheme, role in (
                        ("source", "p25-radio", "sender"),
                        ("talkgroup", "p25-group", "group"),
                        ("system", "p25-system", "network"),
                    )
                    if k in fields
                ]
                yield (hit.at + first * radio.P25.sps) / radio.P25.rate, fields
            if bits[0]:
                break
