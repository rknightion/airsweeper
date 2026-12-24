"""Versioned speech parameters inside the media, independent of file renames.

One block per PCM segment. The header holds codec, initial samples to skip and
samples retained at 8 kHz. A record has C0 and total correction counts then
49 or 88 hard bits, MSB first. Sample times refer to the call playback clock.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

HEADER = struct.Struct(">BHI")
SIZE = {1: 9, 2: 9, 3: 13}
OWNER = b"airsweeper/mbe/1\0"
FRAME = 160


@dataclass(frozen=True)
class Frame:
    rate: int
    sample: int
    skip: int
    length: int
    c0: int
    total: int
    bits: bytes


def blocks(data: bytes) -> Iterator[tuple[int, int, int, bytes]]:
    pos = 0
    while pos < len(data):
        if len(data) - pos < HEADER.size:
            raise ValueError("incomplete voice header")
        mode, skip, length = HEADER.unpack_from(data, pos)
        if mode not in SIZE or skip >= FRAME or not length:
            raise ValueError("invalid voice header")
        pos += HEADER.size
        end = pos + ((skip + length + FRAME - 1) // FRAME) * SIZE[mode]
        if end > len(data):
            raise ValueError("incomplete voice records")
        yield mode, skip, length, data[pos:end]
        pos = end


def records(data: bytes) -> Iterator[Frame]:
    sample = 0
    for mode, skip, length, payload in blocks(data):
        for pos in range(0, len(payload), SIZE[mode]):
            n = min(FRAME - skip, length)
            row = payload[pos : pos + SIZE[mode]]
            yield Frame((2450, 2400, 4400)[mode - 1], sample, skip, n, row[0], row[1], row[2:])
            sample += n
            length -= n
            skip = 0


def _journal(wav: Path) -> Path:
    return wav.parent.parent / ".voice" / str(wav.stat().st_ino)


def order(wav: Path) -> int:
    journal = _journal(wav)
    if journal.exists():
        with journal.open("rb") as stream:
            return int(stream.read(8), 16)
    return wav.stat().st_mtime_ns


def capture(wav: Path, samples: int) -> bytes:
    journal = _journal(wav)
    if not journal.exists():
        return b""
    raw = journal.read_bytes()[8:]
    if not raw or raw[0] not in SIZE or (len(raw) - 1) * FRAME != samples * SIZE[raw[0]]:
        raise ValueError("voice records do not match PCM")
    return HEADER.pack(raw[0], 0, samples) + raw[1:]


def fusion(log: str, lengths: list[int]) -> list[bytes]:
    """Neo's Fusion reader has one channel. Require a complete ordered match."""
    rows = re.findall(
        r" (AMBE|IMBE) ([A-F0-9]+) err = \[([0-9A-Fa-f]{1,2})\] \[([0-9A-Fa-f]{1,2})\]", log
    )
    if len(rows) * FRAME != sum(lengths) or any(n <= 0 or n % FRAME for n in lengths):
        return []
    result = []
    index = 0
    for n in lengths:
        group = rows[index : index + n // FRAME]
        index += len(group)
        mode = 1 if group[0][0] == "AMBE" else 3
        data = bytearray(HEADER.pack(mode, 0, n))
        for kind, bits, first, total in group:
            if kind != group[0][0] or len(bits) != 2 * (SIZE[mode] - 2):
                return []
            data.extend((int(first, 16), int(total, 16)))
            data.extend(bytes.fromhex(bits))
        result.append(bytes(data))
    return result


def append_pcm(path: Path, data: bytes) -> None:
    """Carry one segment through private WAV staging in a RIFF extension chunk."""
    with path.open("r+b") as f:
        f.seek(0, 2)
        f.write(b"asvf" + struct.pack("<I", len(data)) + data + bytes(len(data) % 2))
        size = f.tell()
        f.seek(4)
        f.write(struct.pack("<I", size - 8))


def segment(path: Path, offset: int, length: int) -> bytes:
    with path.open("rb") as f:
        f.seek(12)
        while chunk := f.read(8):
            if len(chunk) != 8:
                return b""
            kind, size = struct.unpack("<4sI", chunk)
            if kind == b"asvf":
                data = f.read(size)
                if len(data) != size:
                    raise ValueError("incomplete voice chunk")
                [(mode, skip, count, payload)] = blocks(data)
                if offset < 0 or length < 1 or offset + length > count:
                    raise ValueError("voice segment outside call")
                first, trim = divmod(skip + offset, FRAME)
                end = (skip + offset + length + FRAME - 1) // FRAME
                return (
                    HEADER.pack(mode, trim, length) + payload[first * SIZE[mode] : end * SIZE[mode]]
                )
            f.seek(size + size % 2, 1)
    return b""


def _size(n: int) -> bytes:
    if not 0 <= n < 1 << 28:
        raise ValueError("voice tag too large")
    return bytes((n >> shift) & 127 for shift in (21, 14, 7, 0))


def _number(raw: bytes) -> int:
    if len(raw) != 4 or max(raw) >= 128:
        raise ValueError("invalid ID3 length")
    return sum(value << shift for value, shift in zip(raw, (21, 14, 7, 0), strict=True))


def attach(path: Path, data: bytes) -> None:
    """Insert a private ID3v2.4 frame before FFmpeg's existing tag frames."""
    raw = path.read_bytes()
    old = 0
    if raw.startswith(b"ID3"):
        if raw[:6] != b"ID3\x04\0\0":
            raise ValueError("expected unextended ID3v2.4")
        old = _number(raw[6:10])
        raw = raw[10:]
        if old > len(raw):
            raise ValueError("truncated ID3 tag")
    frame = b"PRIV" + _size(len(OWNER) + len(data)) + b"\0\0" + OWNER + data
    path.write_bytes(b"ID3\x04\0\0" + _size(len(frame) + old) + frame + raw)


def read(path: Path) -> Iterator[Frame]:
    """Read saved records without decoding, logging or copying the MP3 audio."""
    with path.open("rb") as f:
        if f.read(6) != b"ID3\x04\0\0":
            return
        remaining = _number(f.read(4))
        while remaining >= 10:
            header = f.read(10)
            if len(header) != 10 or not header[0]:
                return
            size = _number(header[4:8])
            remaining -= 10 + size
            if remaining < 0:
                raise ValueError("voice frame outside tag")
            payload = f.read(size)
            if len(payload) != size:
                raise ValueError("truncated ID3 frame")
            if header[:4] == b"PRIV" and payload.startswith(OWNER):
                yield from records(payload[len(OWNER) :])
                return
