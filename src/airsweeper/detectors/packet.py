"""TARPN IL2P draft 0.6, legacy IL2P baseline FEC and FX.25 revision 01.06.

The detector keeps only frame counts. The shared AX.25 reader checks addresses and the
inner HDLC FCS for FX.25. IL2P has a separate shortened code on each scrambled block.

The four-level variant uses the MMDVM-TNC mode 2 outer sync and requires the trailer.
In six seconds there are fewer than two million bit positions including both polarities
and all timings. With exact sync (one error requires the extra FCS), even a short baseline packet must pass two uncorrected
16-bit checks, giving under 2 million / 2**56 noise hits. A repaired header requires
at least sixteen payload check bytes or a separate Hamming-protected FCS. For sixteen check
bytes at most 239 data bytes are used. The fraction within eight symbol errors is bounded
by sum(comb(255,i)*255**i for i in range(9))/256**16. We also require valid AX.25
addresses. The FX.25 tag alone has 64 bits and must precede a checked codeword and FCS.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Literal

import numpy as np
from scipy import ndimage

from airsweeper.channel import Channel
from airsweeper.detectors import hdlc
from airsweeper.detectors.base import Context
from airsweeper.detectors.reed_solomon import ReedSolomon
from airsweeper.model import Candidate, Certainty, Evidence, Fact, score_count

IL = ReedSolomon(0x11D, 0)
FX = ReedSolomon(0x11D, 1)
SYNC = 0xF15E48
# Correlation tag, transmitted information octets and parity octets, FX.25 table 1.
TAGS = (
    (0xB74DB7DF8A532F3E, 239, 16),
    (0x26FF60A600CC8FDE, 128, 16),
    (0xC7DC0508F3D9B09E, 64, 16),
    (0x8F056EB4369660EE, 32, 16),
    (0x6E260B1AC5835FAE, 223, 32),
    (0xFF94DC634F1CFF4E, 128, 32),
    (0x1EB7B9CDBC09C00E, 64, 32),
    (0xDBF869BD2DBB1776, 32, 32),
    (0x3ADB0C13DEAE2836, 191, 64),
    (0xAB69DB6A543188D6, 128, 64),
    (0x4A4ABEC4A724B796, 64, 64),
)
CALL = re.compile(rb"[A-Z0-9]{1,6} *")
HAMMING = bytes.fromhex("00 71 62 13 54 25 36 47 38 49 5a 2b 6c 1d 0e 7f")
PID = {2: 0x20, 3: 1, 4: 6, 5: 7, 6: 8, 11: 204, 12: 205, 13: 206, 14: 207, 15: 240}
UNNUMBERED = (0x2F, 0x43, 0x0F, 0x63, 0x87, 0x03, 0xAF, 0xE3)


def _descramble(block: bytes) -> bytes:
    value = int.from_bytes(block, "big")
    seed = int.from_bytes((b"\x0f\x80" + bytes(len(block)))[: len(block)], "big")
    return (value ^ (value >> 4) ^ (value >> 9) ^ seed).to_bytes(len(block), "big")


def _field(data: bytes, bit: int) -> int:
    return sum(((byte >> bit) & 1) << i for i, byte in enumerate(reversed(data)))


def _expand(head: bytes, payload: bytes) -> bytes:
    """Rebuild a compressed frame for the optional end-to-end check."""
    if not head[1] & 128:
        return payload
    pid = _field(head[1:5], 6)
    ctrl = _field(head[5:12], 6)
    ui = bool(head[0] & 64)
    pf, cmd = (ctrl & 64) >> 2, bool(ctrl & 4)
    nr = (ctrl & 56) << 2
    if not pid:
        tail = bytes([nr | pf | ((ctrl & 3) << 2) | 1])
    elif pid == 1:
        tail = bytes([UNNUMBERED[(ctrl >> 3) & 7] | pf])
    elif pid in PID:
        tail = bytes([3 | pf if ui else nr | pf | ((ctrl & 7) << 1), PID[pid]])
        cmd |= not ui
    else:
        return b""
    raw = bytearray()
    for start, ssid, command, last in ((0, head[12] >> 4, cmd, 0), (6, head[12] & 15, not cmd, 1)):
        name = bytes((b & 63) + 32 for b in head[start : start + 6])
        if not CALL.fullmatch(name):
            return b""
        raw.extend(c << 1 for c in name)
        raw.append(96 | ssid << 1 | int(command) << 7 | last)
    return bytes(raw) + tail + payload


def _trailer(raw: bytes, trailer: bytes) -> bool:
    if len(trailer) != 4:
        return False
    crc = 0
    for octet in trailer:
        nibble = next((i for i, v in enumerate(HAMMING) if (octet ^ v).bit_count() <= 1), None)
        if nibble is None:
            return False
        crc = (crc << 4) | nibble
    return hdlc.check_passes(raw + crc.to_bytes(2, "little"))


def il2p_frame(data: bytes, *, require_fcs: bool = True) -> bytes | None:
    if len(data) < 15:
        return None
    header = IL.correct(data[:15], 2)
    if header is None:
        return None
    head = _descramble(header[:13])
    size = _field(head[2:12], 7)
    if not head[1] & 128 and (size < 15 or any(v & 127 for v in head[:12]) or head[12]):
        return None
    for limit in (239, 247):
        if limit == 247 and head[0] & 128:
            break
        count = max(1, (size + limit - 1) // limit)
        small, extra = divmod(size, count)
        checks = 16 if limit == 239 else 2 + 2 * sum(small > v for v in (61, 123, 185))
        pos = 15
        body = bytearray()
        pristine = header == data[:15]
        for i in range(count if size else 0):
            end = pos + small + int(i < extra) + checks
            if end > len(data):
                break
            block = IL.correct(data[pos:end], checks)
            if block is None:
                break
            pristine &= block == data[pos:end]
            body.extend(_descramble(block[:-checks]))
            pos = end
        else:
            raw = _expand(head, bytes(body))
            if hdlc.parse_ax25(raw) is None:
                continue
            if _trailer(raw, data[pos : pos + 4]):
                return raw
            if not require_fcs and size and (pristine or checks == 16):
                return raw
    return None


def il2p(data: bytes, *, require_fcs: bool = False) -> bool:
    return il2p_frame(data, require_fcs=require_fcs) is not None


def fx25_frames(word: bytes, size: int, parity: int) -> Iterator[bytes]:
    if len(word) != size + parity:
        return
    # Shortening removes the zero fill between information and parity.
    full = word[:size] + bytes(255 - size - parity) + word[size:]
    block = FX.correct(full, parity)
    if block is None or any(block[size:-parity]):
        return
    bits = np.unpackbits(np.frombuffer(block[:size], np.uint8), bitorder="little")
    for _, _, raw in hdlc.checked_frames(bits, 17, size):
        if hdlc.parse_ax25(raw):
            yield raw


def fx25(word: bytes, size: int, parity: int) -> bool:
    return next(fx25_frames(word, size, parity), None) is not None


def _pattern(value: int, size: int, order: Literal["little", "big"]) -> bytes:
    return np.unpackbits(
        np.frombuffer(value.to_bytes(size, order), np.uint8), bitorder=order
    ).tobytes()


def _starts(stream: bytes, pattern: bytes) -> Iterator[int]:
    pos = stream.find(pattern)
    while pos >= 0:
        yield pos + len(pattern)
        pos = stream.find(pattern, pos + 1)


IL_MARKS = tuple((_pattern(SYNC ^ mask, 3, "big"), int(bool(mask))) for mask in (0, 0xFFFFFF))
FX_MARKS = tuple((_pattern(tag, 8, "little"), size, checks) for tag, size, checks in TAGS)


def _near_sync(stream: bytes, mark: bytes) -> Iterator[tuple[int, bool]]:
    """At least one twelve-bit half must be exact."""
    for end in _starts(stream, mark[:12]):
        if end + 12 > len(stream):
            continue
        errors = sum(a != b for a, b in zip(stream[end : end + 12], mark[12:], strict=True))
        if errors <= 1:
            yield end + 12, bool(errors)
    for end in _starts(stream, mark[12:]):
        if (
            end >= 24
            and sum(a != b for a, b in zip(stream[end - 24 : end - 12], mark[:12], strict=True))
            == 1
        ):
            yield end, True


def _audio(hz: hdlc.Floats, rate: int) -> Iterator[tuple[hdlc.Bits, int]]:
    """Differential BPSK and QPSK on a 1500 Hz audio subcarrier."""
    step = rate / 1200
    base = ndimage.uniform_filter1d(
        hz * np.exp(-2j * np.pi * 1500 / rate * np.arange(hz.size)), round(step)
    )
    for phase in range(hdlc.TIMINGS):
        at = np.arange(phase * step / hdlc.TIMINGS, hz.size - 1, step).round().astype(int)
        z = base[at]
        d = z[1:] * z[:-1].conj()
        yield (d.real > 0).astype(np.uint8), 1200
        yield (
            np.column_stack((d.real + d.imag > 0, d.real - d.imag > 0)).astype(np.uint8).ravel(),
            2400,
        )


def four_level_frames(hz: hdlc.Floats, rate: int) -> Iterator[tuple[float, bytes]]:
    """Use the outer sync to fit the bias, polarity and separation of the four levels."""
    step = rate / 4800
    if step < 2 or hz.size < 92 * step:
        return
    template = np.array([3, 3, -3, 3, 3, 3, 3, -3, -3, 3, -3, -3, 3, -3, -3, -3], float)
    filtered = hdlc.smooth(hz, 0.75 * step)
    for phase in range(hdlc.TIMINGS):
        at = np.arange(phase * step / hdlc.TIMINGS, hz.size - 1, step).round().astype(int)
        levels = filtered[at].astype(float)
        projection = np.correlate(levels, template, "valid")
        total = np.cumsum(np.r_[0.0, levels])
        energy = np.cumsum(np.r_[0.0, levels**2])
        variation = energy[16:] - energy[:-16] - (total[16:] - total[:-16]) ** 2 / 16
        for i in np.flatnonzero(
            (abs(projection) > 144 * 160) & (projection**2 > 144 * 0.81 * variation)
        ):
            gain = projection[i] / 144
            dibits = (levels[i + 16 : i + 16 + 4488] - levels[i : i + 16].mean()) / gain
            data = np.packbits(
                np.column_stack((dibits < 0, abs(dibits) > 2))[: len(dibits) // 4 * 4]
            ).tobytes()
            if raw := il2p_frame(data, require_fcs=True):
                yield (i + 16) / 4800, raw


def _four_level(hz: hdlc.Floats, rate: int) -> Iterator[float]:
    for when, _ in four_level_frames(hz, rate):
        yield when


def frames(
    bits: hdlc.Bits, direct: bool, *, require_fcs: bool = True
) -> Iterator[tuple[str, int, bytes]]:
    stream = bits.tobytes()
    for mark, flip in IL_MARKS:
        for pos, damaged in _near_sync(stream, mark):
            length = min(1122, (bits.size - pos) // 8)
            if raw := il2p_frame(
                np.packbits(bits[pos : pos + 8 * length] ^ flip).tobytes(),
                require_fcs=require_fcs or damaged,
            ):
                yield "il2p", pos, raw
    levels = hdlc.Packet9600.unscramble(bits) if direct else bits
    line = 1 - (levels[:-1] ^ levels[1:])
    stream = line.tobytes()
    for mark, size, checks in FX_MARKS:
        for pos in _starts(stream, mark):
            end = pos + 8 * (size + checks)
            if end <= line.size:
                word = np.packbits(line[pos:end], bitorder="little").tobytes()
                for raw in fx25_frames(word, size, checks):
                    yield "fx25", pos + 1, raw


def _read(bits: hdlc.Bits, direct: bool) -> Iterator[tuple[str, int]]:
    for mode, pos, _ in frames(bits, direct, require_fcs=False):
        yield mode, pos


class PacketRadio:
    name = "packet-fec"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("il2p", "fx25")
    needs = ()
    facts: Mapping[str, Fact] = {"frames": hdlc.FRAMES}

    def wants(self, candidate: Candidate) -> bool:
        return 3500 <= candidate.width_hz <= 50000 and candidate.on_air_s >= 0.015

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        air = hdlc.heard(subject, 6, 0.015)
        found: dict[str, set[float]] = {key: set() for key in self.types}
        for start, end in air.stretches:
            hz = np.clip(air.hz[start:end], -10000, 10000)
            for when in _four_level(hz, air.rate):
                found["il2p"].add(start / air.rate + when)
            if hz.size >= air.rate * 0.06:
                for symbols, baud in _audio(hz, air.rate):
                    for key, pos in _read(symbols, False):
                        found[key].add(start / air.rate + pos / baud)
            for speed in (4800, 9600, 1200, 2400):
                step = air.rate / speed
                if step < 2 or hz.size < 144 * step:
                    continue
                direct = hdlc.smooth(hz, step * 0.8)
                paths = [(direct, True)]
                if speed == 1200:
                    tones = hdlc.tones(hz, air.rate, 1200, 2200, 1200)
                    if tones is not None:
                        paths.append((tones, False))
                for values, is_direct in paths:
                    for bits in hdlc.slices(values, [(0, hz.size)], step):
                        for key, pos in _read(bits, is_direct):
                            t = start / air.rate + pos / speed
                            found[key].add(t)
        for key, times in found.items():
            if times:
                count = 1 + int(np.count_nonzero(np.diff(sorted(times)) > 0.002))
                yield Evidence(key, Certainty.DECODED, score_count(count, 1), {"frames": count})


DETECTORS = (PacketRadio(),)
