"""Narrow telemetry and test transmissions.

Wize Regional Parameters v1.2 §4.7, tables 9 and 10 specify LD1200. TI DN509
describes the PN9 sequence. The F68D marker, pattern length and four-tone
mapping are empirical. HDLC flags, stuffing and FCS follow ISO/IEC 13239.
No link layer, meter data or addresses are interpreted.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping

import numpy as np
from scipy import signal

from airsweeper.channel import Channel
from airsweeper.detectors.hdlc import checked_frames
from airsweeper.detectors.srd import Bits, Floats, _bursts, _packet_period
from airsweeper.model import Candidate, Certainty, Evidence, Fact, score_count

from .base import Context

BLOCKS = {51: (8,) * 4 + (7,) * 3, 63: (8,) * 2 + (7,) * 7}
PREAMBLE = np.unpackbits(np.array([0x88] * 15 + [0x87], np.uint8))
CHANGES = PREAMBLE[:-1] ^ PREAMBLE[1:]


def _parity() -> Bits:
    """Rows rotate in groups of sixteen. Data bits and parity octets run low first."""
    rows = []
    for seed in (0xC23CB311712CBD07, 0x2E9BEC1EC284706F, 0x857262A3E7D0EF87, 0xDAA64ED59472F9F8):
        words = np.unpackbits(np.frombuffer(seed.to_bytes(8, "big"), np.uint8)).reshape(4, 16)
        rows.extend(np.roll(words, -i, axis=1).ravel() for i in range(16))
    return np.array(rows).reshape(8, 8, 8, 8)[:, ::-1, ::-1, :].reshape(64, 64)


def _dispersion() -> Bits:
    seq = [int(bit) for bit in "101110010101"]
    while len(seq) < 1084:
        seq.append(seq[-6] ^ seq[-8] ^ seq[-11] ^ seq[-12])
    seq[128:144] = [0] * 16  # The midamble advances the register but stays clear.
    return np.array(seq, np.uint8)


def _pn9() -> Bits:
    seq = [1] * 9
    while len(seq) < 5360:
        seq.append(seq[-9] ^ seq[-4])
    return np.array(seq, np.uint8).reshape(-1, 8)[:, ::-1].ravel()


PARITY = _parity()
MASK = _dispersion()
PATTERN = _pn9()
MARKER = np.unpackbits(np.array([0xF6, 0x8D], np.uint8))


def _wize(symbols: Bits) -> int | None:
    """Verify every parity bit and the CRC, without attempting error correction."""
    bits = (1 ^ np.bitwise_xor.accumulate(symbols)) ^ MASK[: symbols.size]
    if np.packbits(bits[128:144]).tobytes() != b"\x64\x7a":
        return None
    length = int(np.packbits(bits[:8])[0])
    if length not in BLOCKS:
        return None
    data = bytearray()
    pos = 0
    for size in BLOCKS[length]:
        if pos == 128:
            pos += 16
        end = pos + 8 * size
        stop = end + 32 + 4 * size
        if stop > bits.size:
            return None
        block = bits[pos:end]
        parity = (block @ PARITY[: block.size, : stop - end]) & 1
        if not np.array_equal(parity, bits[end:stop]):
            return None
        data.extend(np.packbits(block).tobytes())
        pos = stop
    crc = 0
    for byte in data[:-1]:
        crc ^= byte
        for _ in range(8):
            crc = (crc << 1 ^ (0x87 if crc & 0x80 else 0)) & 255
    return length if crc ^ 255 == data[-1] else None


def _sample(iq: np.ndarray, rate: int, baud: int, width: float) -> Iterator[Bits]:
    """Fit the clock once per burst. Try the phases with the clearest tones first."""
    if rate <= 2 * width:
        return
    offset = np.angle(np.vdot(iq[:-1], iq[1:]))
    base = iq * np.exp(-1j * offset * np.arange(iq.size))
    filtered = signal.fftconvolve(base, signal.firwin(129, width, fs=rate), "same")
    track = np.angle(filtered[1:] * filtered[:-1].conj()) * rate / (2 * np.pi)
    level = signal.fftconvolve(track, signal.firwin(81, 0.65 * baud, fs=rate), "same")
    trim = round(rate * 0.002)
    period = _packet_period(level[trim:-trim], rate / baud, 0.01)
    samples = np.arange(level.size)
    grids = []
    for phase in (0, 0.25, 0.5, 0.75):
        positions = np.arange(phase * period, level.size - 1, period)
        grids.append(np.interp(positions, samples, level))
    for values in sorted(grids, key=np.std, reverse=True):
        yield _slice(values, baud)


def _slice(values: Floats, baud: int) -> Bits:
    low, high = np.percentile(values, [10, 90])
    values = values - (low + high) / 2
    if baud == 2400:
        return (values > 0).astype(np.uint8)
    edge = (high - low) / 3
    return np.digitize(values, [-edge, 0, edge]).astype(np.uint8)


def _lengths(symbols: Bits) -> list[int]:
    pairs = np.array([1, 3, 2, 0], np.uint8)[symbols]
    bits = np.column_stack((pairs >> 1, pairs & 1)).ravel()
    clear = (bits[17:] ^ bits[5:-12] ^ bits[:-17]).astype(np.uint8)
    # A continuous telemetry channel carries runs of idle flags. A single
    # chance FCS among arbitrary flag pairs is insufficient.
    if b"\x00\x01\x01\x01\x01\x01\x01\x00" * 4 not in clear.tobytes():
        return []
    return [len(data) + 2 for _, _, data in checked_frames(clear, 4, 2048)]


def _match(bits: Bits, pattern: Bits, errors: int) -> Iterator[int]:
    if bits.size < pattern.size:
        return
    difference = np.correlate(2 * bits.astype(float) - 1, 2 * pattern.astype(float) - 1, "valid")
    for at in np.flatnonzero(difference >= pattern.size - 2 * errors).tolist():
        yield at + pattern.size


class Telemetry:
    name = "telemetry"
    version = 1
    scope = "channel"
    needs: tuple[str, ...] = ()
    types = ("wize-ld1200", "pn9-2400", "telemetry-4fsk")
    facts: Mapping[str, Fact] = {
        "frames": Fact("", 1, 100_000),
        "bytes": Fact("", 1, 2048),
        "blocks": Fact("", 7, 9),
        "bits": Fact("", 5360, 5360),
        "errors": Fact("", 0, 160),
        "check": Fact(words=frozenset({"LDPC and CRC-8", "CRC-16/X-25"})),
    }

    def wants(self, candidate: Candidate) -> bool:
        return 1500 <= candidate.width_hz <= 20_000 and candidate.longest_s >= 0.15

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        meters, frames, errors = [], [], []
        for burst in _bursts(subject, slow=True, limit_s=2.6):
            if burst.seconds < 0.15:
                continue
            if 0.405 <= burst.seconds <= 0.53:
                for bits in _sample(burst.iq, subject.rate_hz, 2400, 2050):
                    length = next(
                        (
                            n
                            for stop in _match(bits, CHANGES, 4)
                            if (n := _wize(bits[stop : stop + MASK.size]))
                        ),
                        None,
                    )
                    if length:
                        meters.append(length)
                        break
            if burst.seconds >= 2.21:
                for bits in _sample(burst.iq, subject.rate_hz, 2400, 4500):
                    matches = [
                        int(np.count_nonzero(bits[end : end + PATTERN.size] != PATTERN))
                        for end in _match(bits, MARKER, 1)
                        if end + PATTERN.size <= bits.size
                    ]
                    if matches and min(matches) <= 160:
                        errors.append(min(matches))
                        break
            choices = [_lengths(s) for s in _sample(burst.iq, subject.rate_hz, 4800, 5700)]
            frames.extend(max(choices, key=len, default=[]))
        if meters:
            size = max(meters)
            yield Evidence(
                "wize-ld1200",
                Certainty.DECODED,
                score_count(len(meters), 1),
                {
                    "frames": len(meters),
                    "bytes": size,
                    "blocks": len(BLOCKS[size]),
                    "check": "LDPC and CRC-8",
                },
            )
        if errors:
            yield Evidence(
                "pn9-2400",
                Certainty.MEASURED,
                1 - min(errors) / 5360,
                {"frames": len(errors), "bits": 5360, "errors": min(errors)},
            )
        if frames:
            yield Evidence(
                "telemetry-4fsk",
                Certainty.DECODED,
                score_count(len(frames), 1),
                {"frames": len(frames), "bytes": max(frames), "check": "CRC-16/X-25"},
            )


DETECTORS = (Telemetry(),)
