"""Clear downlink broadcasts. ETSI EN 300 392-2 V3.8.1 tables 9.9, 21.76 and 18.17."""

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


def _soft(values: np.ndarray, cell: dict) -> np.ndarray:
    width = values.shape[1] * 2
    seed = 3
    if cell["colour_code"]:
        seed |= cell["mcc"] << 22 | cell["mnc"] << 8 | cell["colour_code"] << 2
    soft = np.stack((values.imag, values.real), axis=2).reshape(len(values), width)
    mask = sum(1 << (32 - n) for n in (1, 2, 4, 5, 7, 8, 10, 11, 12, 16, 22, 23, 26, 32))
    for i in range(width):
        bit = (seed & mask).bit_count() % 2
        seed = (seed >> 1) | (bit << 31)
        if bit:
            soft[:, i] *= -1
    return soft


# Systematic parity columns from the shortened Reed-Muller matrix in EN 300 392-2 (8.13).
_RM = (
    0x9B60,
    0x2DE0,
    0xFC20,
    0xE03C,
    0x983A,
    0x5436,
    0x2C2E,
    0xFFDF,
    0x8339,
    0x42B5,
    0x21AD,
    0x1273,
    0x096B,
    0x04E7,
)


def _assign(values: np.ndarray, cell: dict, delta: int) -> dict | None:
    if len(values) != 15:
        return None
    bits = (_soft(values[None], cell)[0] < 0).astype(np.uint8)
    check = 0
    for enabled, row in zip(bits[:14], _RM, strict=True):
        if enabled:
            check ^= row
    if int(fourfsk.number(bits[14:])) != check:
        return None
    index = (cell["frame"] - 1) * 4 + cell["slot"] - 1 + delta
    frame = index // 4 % 18 + 1
    header = int(fourfsk.number(bits[:2]))
    first = int(fourfsk.number(bits[2:8]))
    second = int(fourfsk.number(bits[8:14]))
    info = {
        "type": "access-assign",
        "variant": "aach",
        "frame_bits": 30,
        "frame_hex": np.packbits(bits).tobytes().hex(),
        "parties": cell["parties"],
        "frame": frame,
        "slot": index % 4 + 1,
        "header": header,
        "field_1": first,
        "field_2": second,
    }
    if header == 0 or (frame == 18 and header != 3):
        info.update(access_code_1=first >> 4, base_length_1=first & 15)
    else:
        info["traffic_marker" if frame == 18 else "downlink_marker"] = first
    if header == 3 and frame != 18:
        info["uplink_marker"] = second
    else:
        info.update(access_code_2=second >> 4, base_length_2=second & 15)
    return info


def _sch(values: np.ndarray, cell: dict) -> np.ndarray:
    """One row per SCH/HD or SCH/F, ETSI EN 300 392-2 clause 8.3."""
    soft = _soft(values, cell)
    width = soft.shape[1]
    stride = 101 if width == 216 else 103
    coded = soft[:, (stride * np.arange(1, width + 1)) % width].reshape(len(values), -1, 3)
    pairs = np.zeros((len(values), width * 2 // 3, 2))
    pairs[:, ::2] = coded[:, :, :2]
    pairs[:, 1::2, 0] = coded[:, :, 2]
    bits = fourfsk.viterbi(pairs, ((0, 1, 4), (0, 2, 3, 4)), 4)
    # A CRC match in random traffic must also be close to its encoded word.
    past = np.pad(bits, ((0, 0), (4, 0)))
    a = bits ^ past[:, 3:-1] ^ past[:, :-4]
    b = bits ^ past[:, 2:-2] ^ past[:, 1:-3] ^ past[:, :-4]
    sent = np.stack((a[:, ::2], b[:, ::2], a[:, 1::2]), axis=2)
    bits[np.count_nonzero(sent != (coded < 0), axis=(1, 2)) > width // 12] = 0
    return bits[:, :-4]


def _access(take, info):
    for key, width in (
        ("immediate", 4),
        ("waiting_time", 4),
        ("attempts", 4),
        ("frame_length_factor", 1),
        ("slot_pointer", 4),
        ("minimum_priority", 3),
    ):
        info[key] = take(width)


def _reselection(take, info):
    for key in (
        "slow_threshold_above_fast",
        "fast_threshold",
        "slow_hysteresis",
        "fast_hysteresis",
    ):
        info[key] = take(4)
        info["measurements"].append({"name": key, "unit": "dB", "value": 2 * info[key]})


def _time(take, info):
    seconds = take(24)
    sign = take(1)
    offset = take(6)
    year = take(6)
    info.update(
        network_time=seconds,
        offset_sign=sign,
        local_offset=offset,
        year=year,
        time_reserved=take(11),
    )
    if seconds < 0xF142FF:
        info["measurements"].append(
            {"name": "seconds_since_january", "unit": "s", "value": seconds * 2}
        )
    if offset <= 56:
        info["measurements"].append(
            {"name": "utc_offset", "unit": "min", "value": (-15 if sign else 15) * offset}
        )


def _ca_cell(take):
    cell = {
        "identifier": take(5),
        "reselection": take(2),
        "synchronised": take(1),
        "load": take(2),
        "carrier": take(12),
    }
    if take(1):
        for name, width in (
            ("carrier_extension", 10),
            ("mcc", 10),
            ("mnc", 14),
            ("location_area", 14),
            ("maximum_power", 3),
            ("minimum_level", 4),
            ("subscriber_class", 16),
            ("services", 12),
            ("timeshare_or_security", 5),
            ("frame_offset", 6),
        ):
            if take(1):
                cell[name] = take(width)
    return cell


def _da_cell(take):
    cell = {
        "identifier": take(8),
        "reselection": take(8),
        "synchronised": take(1),
        "wide_area": take(1),
        "path_measurements": take(2),
        "load_known": take(1),
    }
    if cell["load_known"]:
        cell["load"] = take(3)
    cell.update(carrier=take(12), modulation=take(3), bandwidth=take(3))
    if take(1):
        for name, width in (
            ("carrier_extension", 10),
            ("mcc", 10),
            ("mnc", 14),
            ("location_area", 14),
            ("local_identifier", 8),
            ("maximum_power", 3),
            ("minimum_level", 4),
            ("subscriber_class", 16),
            ("services", 7),
            ("security", 3),
            ("frame_offset", 6),
            ("reserved_1", 3),
            ("reserved_2", 4),
            ("reserved_3", 8),
        ):
            if take(1):
                cell[name] = take(width)
    return cell


def _channels(take, info, cell_width):
    # EN 300 392-2 tables 18.3 and 18.4 have the same final six optional elements.
    for name, count_width, neighbour, irregular in (
        ("classes", 4, False, False),
        ("neighbour_classes", 5, True, False),
        ("irregular", 5, False, True),
        ("neighbour_irregular", 6, True, True),
    ):
        if not take(1):
            continue
        entries = []
        for _ in range(take(count_width)):
            entry = {}
            if neighbour:
                entry["cell"] = take(cell_width)
            entry.update(
                identifier=take(5 if irregular else 4),
                modulation=take(3),
                bandwidth=take(3),
                maximum_power=take(3),
                minimum_level=take(4),
                reserved=take(5),
            )
            if irregular:
                entry["carrier"] = take(12)
                if take(1):
                    entry["carrier_extension"] = take(10)
            else:
                entry["relative_power"] = take(5)
            entries.append(entry)
        info[name] = entries
    for key in ("reserved_a", "reserved_b"):
        if take(1):
            info[key] = take(32)


def _remove(take, info):
    def channels():
        return {
            "classes": [take(4) for _ in range(take(4))],
            "channels": [take(5) for _ in range(take(5))],
        }

    for name, width in (("remove_ca", 5), ("remove_da", 8)):
        if take(1):
            cells = []
            for _ in range(take(width)):
                cell = {"identifier": take(width), "remove_cell": bool(take(1))}
                if not cell["remove_cell"]:
                    cell.update(channels())
                cells.append(cell)
            info[name] = cells
    if take(1):
        info["remove_serving"] = channels()
    for i, width in enumerate((8, 8, 16, 32)):
        if take(1):
            info[f"reserved_{i}"] = take(width)


def _short_data(take, info):
    # EN 300 392-2, tables 14.13 and 14.14, within a clear all-stations MAC-RESOURCE.
    kind = take(5)
    party = take(2)
    if kind not in (8, 15) or party not in (1, 2):
        return False
    source = take(24)
    info.update(cmce_pdu=kind, calling_party_type=party, source=source)
    if party == 2:
        extension = take(24)
        info.update(
            calling_party_extension=extension,
            source_mcc=extension >> 14,
            source_mnc=extension & 16383,
        )
        info["parties"].append(
            {
                "scheme": "tetra-tsi",
                "role": "sender",
                "value": f"{extension >> 14}-{extension & 16383}-{source}",
            }
        )
    else:
        info["parties"].append({"scheme": "tetra-ssi", "role": "sender", "value": str(source)})
    if kind == 8:
        info.update(type="broadcast-status", status=take(16))
    else:
        form = take(2)
        size = take(11) if form == 3 else 16 << form
        if form == 3 and size < 8:
            return False
        info.update(type="broadcast-sds", short_data_type=form, data_bits=size)
        data = bytearray(take(8) for _ in range(size // 8))
        if size % 8:
            data.append(take(size % 8) << (8 - size % 8))
        if form == 3:
            protocol = data[0]
            info["protocol_id"] = protocol
            # Encrypted SDS, key management, authentication and nested messages are opaque.
            if protocol in (1, 7, 8, 12, 136, 140):
                info.update(encrypted=protocol in (8, 136), payload_skipped=True)
                return True
            if protocol in (2, 9):
                if size < 16 or data[1] & 128:
                    return False
                info["text_coding"] = data[1]
                if size % 8 == 0 and data[1] == 1:
                    info["text"] = data[2:].decode("latin-1")
        info["data_hex"] = data.hex()
    info["optional_elements"] = bool(take(1))
    return True


def _network(take, info):
    # Only unfragmented, unencrypted MAC-RESOURCE to the all-stations SSI.
    for key, width in (
        ("fill", 1),
        ("grant_position", 1),
        ("encryption_mode", 2),
        ("random_access", 1),
        ("length", 6),
        ("address_type", 3),
    ):
        info[key] = take(width)
    if info["encryption_mode"] or info["address_type"] != 1 or take(24) != 0xFFFFFF:
        return False
    if take(1):
        info["power_control"] = take(4)
    if take(1):
        info["slot_grant"] = take(8)
    if take(1) or take(4) != 2:
        return False
    info["broadcast_address"] = 0xFFFFFF
    discriminator = take(3)
    if discriminator == 2:
        return _short_data(take, info)
    if discriminator != 5:
        return False
    kind = take(3)
    info["mle_pdu"] = kind
    if kind == 2:
        info["type"] = "network-broadcast"
        _reselection(take, info)
        info["cell_load_ca"] = take(2)
        if take(1):
            if take(1):
                _time(take, info)
            if take(1):
                info["neighbours"] = [_ca_cell(take) for _ in range(take(3))]
    elif kind == 3:
        info["type"] = "network-extension"
        if take(1):
            _channels(take, info, 5)
    elif kind == 7:
        extension = take(4)
        info["mle_extension"] = extension
        if extension == 1:
            info["type"] = "network-remove"
            if take(1):
                _remove(take, info)
        elif extension == 0:
            info.update(type="network-da", reserved=take(3))
            if take(1):
                if take(1):
                    info["reserved_da"] = take(14)
                if take(1):
                    info["identifier_da"] = take(8)
                if take(1):
                    _reselection(take, info)
                if take(1):
                    info["cell_load_da"] = take(3)
                if take(1):
                    _time(take, info)
                if take(1):
                    info["ca_cell"] = _ca_cell(take)
                if take(1):
                    info["neighbours_da"] = [_da_cell(take) for _ in range(take(3))]
                _channels(take, info, 8)
        else:
            return False
    else:
        return False
    return True


def _broadcast(bits: np.ndarray, cell: dict) -> dict | None:
    if fourfsk.crc16(bits, start=65535) != 0x1D0F:
        return None
    if len(bits) == 140 and int(fourfsk.number(bits[:4])) == 8:
        return _sysinfo(bits, cell)
    at = 0
    limit = len(bits) - 16

    def take(n):
        nonlocal at
        at += n
        if at > limit:
            raise ValueError
        return int(fourfsk.number(bits[at - n : at]))

    info: dict = {
        "variant": "sch-hd" if len(bits) == 140 else "sch-f",
        "parties": cell["parties"].copy(),
        "measurements": [],
    }
    try:
        kind = take(2)
        if kind == 2 and take(2) == 1:
            info.update(type="access-define", assigned=take(1), access_code=take(2))
            _access(take, info)
            option = take(2)
            info["optional_flag"] = option
            if option == 1:
                info["subscriber_class"] = take(16)
            if option == 2:
                info["gssi"] = take(24)
                info["parties"].append(
                    {"scheme": "tetra-group", "role": "group", "value": str(info["gssi"])}
                )
            if take(3) != 4:
                return None
            limit = at
        elif kind == 0:
            limit = 8 * int(fourfsk.number(bits[7:13]))
            if limit > len(bits) - 16 or not _network(take, info):
                return None
        else:
            return None
    except ValueError:
        return None
    # Other PDUs in this block may be addressed. Retain only the broadcast.
    if info.get("payload_skipped"):
        return info
    info.update(frame_bits=limit, frame_hex=np.packbits(bits[:limit]).tobytes().hex())
    return info


def _normal(step, anchors):
    for name in ("n", "p"):
        match = radio._match(step, radio.PATTERNS[name])
        by_cell = {}
        for place in radio._peaks(match, 0.87):
            if place < 115 * radio.SPS or place + 127 * radio.SPS > len(step):
                continue
            # Y begins 107 symbols into its slot, N/P begins at 122.
            anchor, cell = min(anchors, key=lambda pair: abs(place - pair[0]))
            delta = (place - anchor) / radio.SPS - 15
            if abs(delta - round(delta / 255) * 255) > 2 or abs(delta) > 20000:
                continue
            bb = np.r_[
                step[place - 7 * radio.SPS : place : radio.SPS],
                step[place + 11 * radio.SPS : place + 19 * radio.SPS : radio.SPS],
            ]
            if assignment := _assign(
                bb * np.exp(-1j * np.angle(match[place])), cell, round(delta / 255)
            ):
                yield int(place) - 7 * radio.SPS, assignment
            key = cell["mcc"], cell["mnc"], cell["colour_code"]
            by_cell.setdefault(key, (cell, []))[1].append(place)
        for cell, places in by_cell.values():
            offsets = np.r_[np.arange(-115, -7), np.arange(19, 127)]
            values = step[np.array(places)[:, None] + radio.SPS * offsets]
            values *= np.exp(-1j * np.angle(match[places]))[:, None]
            if name == "p":
                values = values.reshape(-1, 108)
            for i, bits in enumerate(_sch(values, cell)):
                if info := _broadcast(bits, cell):
                    burst = i if name == "n" else i // 2
                    offset = 19 if name == "p" and i % 2 else -115
                    yield int(places[burst]) + offset * radio.SPS, info


def _sysinfo(bits: np.ndarray, cell: dict) -> dict:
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
    if info["optional_flag"] < 2:
        info["common_frames"] = field(62, 20)
    elif info["optional_flag"] == 3:
        section = field(73, 2)
        info.update(
            security_information=field(62, 8),
            sds_addressing=field(70, 2),
            gck_supported=field(72, 1),
            section=section,
            section_bits=field(75, 7),
        )
        labels = (
            (
                "data_priority",
                "extended_advanced_links",
                "qos",
                "d8psk",
                "section_2",
                "section_3",
                "section_4",
            ),
            ("qam_25", "qam_50", "qam_100", "qam_150"),
        )
        if section < 2:
            for i, key in enumerate(labels[section]):
                info[key] = bool(bits[75 + i])
    else:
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
        anchors = []
        for place, row, received in zip(places, radio._viterbi(coded), coded, strict=True):
            bits = np.asarray(row, dtype=np.uint8)
            sample = base + round((int(place) - 60 * radio.SPS) * RATE / radio.RATE)
            if not radio._checks(bits):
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
            anchors.append((int(place), fields))
            if start <= sample < start + 4 * RATE:
                yield sample, fields
            bbstart = int(place) + 19 * radio.SPS
            bb = step[bbstart : bbstart + 15 * radio.SPS : radio.SPS]
            when = base + round(bbstart * RATE / radio.RATE)
            if start <= when < start + 4 * RATE and (
                assignment := _assign(bb * np.exp(-1j * np.angle(match[place])), fields, 0)
            ):
                yield when, assignment
            first = int(place) + 34 * radio.SPS
            values = step[first : first + 108 * radio.SPS : radio.SPS] * np.exp(
                -1j * np.angle(match[place])
            )
            at = sample + round(94 * RATE / radio.SYMBOL_RATE)
            if (
                len(values) == 108
                and start <= at < start + 4 * RATE
                and (info := _broadcast(_sch(values[None], fields)[0], fields))
            ):
                yield at, info
        if anchors:
            for pos, info in _normal(step, anchors):
                at = base + round(pos * RATE / radio.RATE)
                if start <= at < start + 4 * RATE:
                    yield at, info


def read(iq: IQ, cut: Cut, hz: int) -> Batch:
    batch = Batch()
    for sample, fields in blocks(iq):
        batch.messages.append(
            {
                "utc": (cut.start.astimezone(UTC) + timedelta(seconds=sample / RATE)).isoformat(),
                "frequency_hz": hz,
                "sample_offset": cut.first + round(sample * cut.rate / RATE),
                "decoder": "tetra-bsch",
                "decoder_version": "5",
                "mode": "tetra",
                "check": "BSCH RCPC and CRC16"
                if fields["type"] == "sync"
                else "BSCH CRC16 and AACH RM"
                if fields["type"] == "access-assign"
                else "BSCH and SCH CRC16",
                "passed": True,
                "decoded": fields,
            }
        )
    return batch
