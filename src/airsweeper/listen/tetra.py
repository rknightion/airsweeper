"""Clear BSCH only. ETSI EN 300 392-2 V3.8.1 tables 9.9, 21.76 and 18.17."""

from collections.abc import Iterator
from datetime import UTC, timedelta

import numpy as np

from airsweeper.detectors import fourfsk
from airsweeper.detectors import tetra as radio
from airsweeper.listen import Batch
from airsweeper.listen.bank import IQ, RATE
from airsweeper.listen.recordings import Cut


def _sync(bits: np.ndarray) -> dict:
    fields = {}
    at = 0
    for key, size in (
        ("system_code", 4),
        ("colour_code", 6),
        ("slot", 2),
        ("frame", 5),
        ("multiframe", 6),
        ("sharing_mode", 2),
        ("reserved_frames", 3),
        ("u_plane_dtx", 1),
        ("frame_18_extension", 1),
        ("reserved", 1),
        ("mcc", 10),
        ("mnc", 14),
        ("neighbour_cell_broadcast", 2),
        ("cell_load_ca", 2),
        ("late_entry", 1),
    ):
        fields[key] = int("".join(map(str, bits[at : at + size])), 2)
        at += size
    fields["slot"] += 1
    return fields


def _sysinfo(step: np.ndarray, place: int, angle: float, cell: dict) -> dict | None:
    """Read only SYSINFO in the second half of the same sync burst (tables 9.9 and 21.65)."""
    first = place + (19 + 15) * radio.SPS
    values = step[first : first + 108 * radio.SPS : radio.SPS] * np.exp(-1j * angle)
    if len(values) != 108:
        return None
    seed = 3
    if cell["colour_code"]:
        seed |= cell["mcc"] << 22 | cell["mnc"] << 8 | cell["colour_code"] << 2
    soft = np.column_stack((values.imag, values.real)).ravel()
    taps = (1, 2, 4, 5, 7, 8, 10, 11, 12, 16, 22, 23, 26, 32)
    mask = sum(1 << (32 - n) for n in taps)
    for i in range(216):
        bit = (seed & mask).bit_count() % 2
        seed = (seed >> 1) | (bit << 31)
        if bit:
            soft[i] *= -1
    coded = soft[(101 * np.arange(1, 217)) % 216].reshape(-1, 3)
    pairs = np.zeros((144, 2))
    pairs[::2] = coded[:, :2]
    pairs[1::2, 0] = coded[:, 2]
    bits = fourfsk.viterbi(pairs[None], ((0, 1, 4), (0, 2, 3, 4)), 4)[0, :140]
    if fourfsk.crc16(bits, start=65535) != 0x1D0F or int(fourfsk.number(bits[:4])) != 8:
        return None

    def field(start: int, size: int) -> int:
        return int(fourfsk.number(bits[start : start + size]))

    info: dict = {
        "type": "sysinfo",
        "variant": "sch-hd",
        "frame_bits": 140,
        "frame_hex": np.packbits(bits).tobytes().hex(),
        "parties": cell["parties"],
        "main_carrier": field(4, 12),
        "band": field(16, 4),
        "offset": field(20, 2),
        "duplex_spacing": field(22, 3),
        "reverse_operation": field(25, 1),
        "secondary_channels": field(26, 2),
        "ms_txpwr_max_cell": field(28, 3),
        "rxlev_access_min": field(31, 4),
        "access_parameter": field(35, 4),
        "downlink_timeout": field(39, 4),
        "key_id_flag": field(43, 1),
        "key_id" if bits[43] else "hyperframe": field(44, 16),
        "optional_flag": field(60, 2),
        "optional_value": field(62, 20),
        "location_area": field(82, 14),
        "subscriber_class": field(96, 16),
    }
    if info["optional_flag"] == 2:
        info.update(
            immediate=field(62, 4),
            waiting_time=field(66, 4),
            attempts=field(70, 4),
            frame_length_factor=field(74, 1),
            slot_pointer=field(75, 4),
            minimum_priority=field(79, 3),
        )
    for i, name in enumerate(
        (
            "registration",
            "deregistration",
            "priority_cell",
            "minimum_mode",
            "migration",
            "roaming",
            "voice",
            "circuit_data",
            "conp",
            "sclnp",
            "air_interface_encryption",
            "advanced_link",
        )
    ):
        info[name] = bool(bits[112 + i])
    hz = (
        info["band"] * 100000000
        + info["main_carrier"] * 25000
        + (0, 6250, -6250, 12500)[info["offset"]]
    )
    info["measurements"] = [{"name": "main_carrier", "value": hz, "unit": "Hz"}]
    return info


def blocks(iq: IQ) -> Iterator[tuple[int, dict]]:
    """Time is the start of the 120-bit block, before the sync training sequence."""
    for start in range(0, len(iq), 4 * RATE):
        base = max(0, start - RATE // 10)
        part = iq[base : start + 4 * RATE + RATE // 10]
        if len(part) < RATE // 200:
            continue
        turn = np.angle(np.vdot(part[:-1], part[1:]))
        if abs(turn) * RATE / (2 * np.pi) > 3200:
            continue
        step = radio._changes(part, RATE)
        match = radio._match(step, radio.PATTERNS["y"])
        places = radio._peaks(match, 0.85)
        places = places[places >= 60 * radio.SPS]
        if not len(places):
            continue
        symbols = step[places[:, None] + radio.SPS * np.arange(-60, 0)]
        symbols *= np.exp(-1j * np.angle(match[places]))[:, None]
        soft = np.stack([symbols.imag, symbols.real], axis=2).reshape(-1, 120)
        coded = (soft * radio._scrambling())[:, 11 * np.arange(1, 121) % 120]
        for place, row, received in zip(places, radio._viterbi(coded), coded, strict=True):
            bits = np.asarray(row, dtype=np.uint8)
            sample = base + round((int(place) - 60 * radio.SPS) * RATE / radio.RATE)
            if not start <= sample < start + 4 * RATE or not radio._checks(bits):
                continue
            # A lone CRC cannot establish an isolated hit. Bound the distance to
            # the transmitted codeword after puncturing (clause 8.2).
            padded = np.pad(bits, (4, 0))
            first = bits ^ padded[3:-1] ^ padded[:-4]
            second = bits ^ padded[2:-2] ^ padded[1:-3] ^ padded[:-4]
            sent = np.column_stack((first[::2], second[::2], first[1::2])).ravel()
            errors = int(np.count_nonzero(sent != (received < 0)))
            if errors > 5:
                continue
            fields = _sync(bits)
            if not 1 <= fields["frame"] <= 18 or not 1 <= fields["multiframe"] <= 60:
                continue
            fields.update(
                type="sync",
                variant="bsch",
                corrected_bits=errors,
                frame_hex=np.packbits(bits[:76]).tobytes().hex(),
                frame_bits=76,
                parties=[
                    {
                        "role": "network",
                        "scheme": "tetra-network",
                        "value": f"{fields['mcc']}:{fields['mnc']}",
                    }
                ],
            )
            yield sample, fields
            if info := _sysinfo(step, int(place), float(np.angle(match[place])), fields):
                yield sample + round(94 * RATE / radio.SYMBOL_RATE), info


def read(iq: IQ, cut: Cut, hz: int) -> Batch:
    batch = Batch()
    for sample, fields in blocks(iq):
        batch.messages.append(
            {
                "utc": (cut.start.astimezone(UTC) + timedelta(seconds=sample / RATE)).isoformat(),
                "frequency_hz": hz,
                "sample_offset": cut.first + round(sample * cut.rate / RATE),
                "decoder": "tetra-bsch",
                "decoder_version": "2",
                "mode": "tetra",
                "check": "BSCH RCPC and CRC16"
                if fields["type"] == "sync"
                else "BSCH and SYSINFO CRC16",
                "passed": True,
                "decoded": fields,
            }
        )
    return batch
