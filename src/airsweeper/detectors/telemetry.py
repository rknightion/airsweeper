"""Narrow telemetry and test transmissions.

Wize Regional Parameters v1.2 §4.7, tables 9 and 10 specify LD1200. TI DN509
describes the PN9 sequence. The F68D marker, pattern length and four-tone
mapping are empirical. HDLC flags, stuffing and FCS follow ISO/IEC 13239.
The 3B28 marker follows MPT 1327 traffic-channel signalling. The pulse widths
are empirical. Neither pattern alone verifies a protocol or a payload.
No link layer, meter data or addresses are interpreted.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping

import numpy as np
from scipy import ndimage, signal

from airsweeper.channel import Channel
from airsweeper.detectors.hdlc import checked_frames, unique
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


def _wize_data(symbols: Bits) -> bytes | None:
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
    return bytes(data) if crc ^ 255 == data[-1] else None


def _wize(symbols: Bits) -> int | None:
    return data[0] if (data := _wize_data(symbols)) else None


def _matched(rate: int) -> Floats:
    """Approximate the root-raised-cosine transmit pulse with 0.225 roll-off."""
    f = np.linspace(0, 0.75, 129)
    response = np.cos(np.pi / 2 * np.clip((f - 0.5) / 0.225 + 0.5, 0, 1))
    return signal.firwin2(
        2 * round(8 * rate / 4800) + 1,
        np.r_[4800 * f, rate / 2],
        np.r_[response, 0],
        fs=rate,
    )


def _gaussian_equaliser(rate: int) -> Floats:
    """Shape the received pulse to a raised cosine with 50% roll-off."""
    # Frequency in cycles per symbol. Compensate for the rectangular
    # symbol and Gaussian smoothing (about a fifth of a symbol).
    f = np.linspace(0, 0.75, 65)
    target = np.cos(np.pi * np.maximum(f - 0.25, 0)) ** 2
    pulse = np.sinc(f) * np.exp(-0.5 * (2 * np.pi * 0.2 * f) ** 2)
    return signal.firwin2(
        2 * round(6 * rate / 4800) + 1,
        np.r_[4800 * f, rate / 2],
        np.r_[target / pulse, 0],
        fs=rate,
    )


def _four_levels(soft: Floats, step: float) -> Bits:
    """Measure the phase at symbol boundaries, in units of one tone spacing."""
    # Estimate tone spacing from a first pass. Keep the nominal
    # spacing within 3%, where noisy decisions can bias the fit.
    edge = np.mean(np.abs(soft))
    tones = np.digitize(soft, [-edge, 0, edge]) - 1.5
    tones -= tones.mean()
    fitted = float(tones @ soft) / max(1.0, float(tones @ tones))
    if abs(fitted - step) > 0.03 * step:
        step = fitted
    if step <= 0:
        return np.zeros(soft.size, np.uint8)
    # All four tones have the same fractional part. Use it to remove
    # residual tuning error without assuming equal numbers of each tone.
    levels = soft / step + 1.5
    levels -= np.angle(np.mean(np.exp(2j * np.pi * levels))) / (2 * np.pi)
    # Adjacent discriminator samples share a phase error with opposite
    # signs. Sum them to cancel it. Follow slow phase drift locally,
    # then subtract just the fractional error at each boundary.
    turns = np.exp(2j * np.pi * np.cumsum(levels))
    reference = np.convolve(turns, np.ones(31), "same")
    residual = np.angle(turns * reference.conj()) / (2 * np.pi)
    return np.clip(np.rint(levels - np.diff(residual, prepend=0)), 0, 3).astype(np.uint8)


def _discriminator(iq: np.ndarray, rate: int, width: float) -> Floats:
    offset = np.angle(np.vdot(iq[:-1], iq[1:]))
    base = iq * np.exp(-1j * offset * np.arange(iq.size))
    filtered = signal.fftconvolve(base, signal.firwin(129, width, fs=rate), "same")
    return np.angle(filtered[1:] * filtered[:-1].conj()) * rate / (2 * np.pi)


def _sample(iq: np.ndarray, rate: int, width: float) -> Iterator[Bits]:
    """Fit the clock once per burst. Try the phases with the clearest tones first."""
    if rate <= 2 * width:
        return
    track = _discriminator(iq, rate, width)
    level = signal.fftconvolve(track, signal.firwin(81, 1560, fs=rate), "same")
    trim = round(rate * 0.002)
    period = _packet_period(level[trim:-trim], rate / 2400, 0.01)
    samples = np.arange(level.size)
    grids = []
    for phase in (0, 0.25, 0.5, 0.75):
        positions = np.arange(phase * period, level.size - 1, period)
        grids.append(np.interp(positions, samples, level))
    for values in sorted(grids, key=np.std, reverse=True):
        low, high = np.percentile(values, [10, 90])
        yield (values > (low + high) / 2).astype(np.uint8)


def _decisions(track: Floats, rate: int) -> Iterator[tuple[Bits, Floats]]:
    """Use one fitted phase per pulse shape. Keep direct and phase-based decisions."""
    samples = np.arange(track.size)
    trim = round(rate * 0.002)
    for taps, spacing, direct in (
        (_matched(rate), 1100, True),
        (_gaussian_equaliser(rate), 1140, False),
    ):
        level = signal.fftconvolve(track, taps, "same")
        period = _packet_period(level[trim:-trim], rate / 4800, 0.01)
        peak = np.sum(level**2 * np.exp(2j * np.pi * samples / period))
        phase = np.angle(peak) / (2 * np.pi) % 1
        positions = np.arange(phase * period, level.size - 1, period)
        soft = np.interp(positions, samples, level)
        if direct:
            # A residual pulse tail can bias the accumulated phase even
            # when the levels at the symbol centres are well separated.
            edge = np.mean(np.abs(soft))
            yield np.digitize(soft, [-edge, 0, edge]).astype(np.uint8), positions
        yield _four_levels(soft, spacing * rate / (4800 * period)), positions


def _frames(symbols: Bits, positions: Floats) -> Iterator[tuple[float, bytes]]:
    pairs = np.array([1, 3, 2, 0], np.uint8)[symbols]
    bits = np.column_stack((pairs >> 1, pairs & 1)).ravel()
    clear = (bits[17:] ^ bits[5:-12] ^ bits[:-17]).astype(np.uint8)
    # A continuous telemetry channel carries runs of idle flags. A single
    # chance FCS among arbitrary flag pairs is insufficient.
    if b"\x00\x01\x01\x01\x01\x01\x01\x00" * 4 not in clear.tobytes():
        return
    for at, _, data in checked_frames(clear, 4, 2048):
        yield float(positions[(at + 17) // 2]), data


def _lengths(iq: np.ndarray, rate: int) -> list[int]:
    if rate <= 9000:
        return []
    track = _discriminator(iq, rate, 4500)
    frames = (
        hit for symbols, positions in _decisions(track, rate) for hit in _frames(symbols, positions)
    )
    # The shortest frame takes over four milliseconds including its flag.
    return [len(data) + 2 for data in unique(frames, rate * 0.001)]


def _match(bits: Bits, pattern: Bits, errors: int) -> Iterator[int]:
    if bits.size < pattern.size:
        return
    difference = np.correlate(2 * bits.astype(float) - 1, 2 * pattern.astype(float) - 1, "valid")
    for at in np.flatnonzero(difference >= pattern.size - 2 * errors).tolist():
        yield at + pattern.size


FFSK_SYNC = np.unpackbits(np.array([0x3B, 0x28], np.uint8))


def _ffsk(track: Floats, rate: int) -> bool:
    """Measure the two audio tones. Their order distinguishes 3B28 from control sync."""
    samples = track[: round(0.5 * rate)]
    window = np.hanning(round(rate * 0.00035))
    samples = np.convolve(samples, window / window.sum(), "same")
    nominal = rate / 1200
    t = np.arange(round(nominal)) / rate
    one, zero = (
        np.abs(np.convolve(samples - samples.mean(), np.exp(2j * np.pi * hz * t), "same"))
        for hz in (1200, 1800)
    )
    level = one - zero
    trim = round(rate * 0.003)
    period = _packet_period(level[trim:-trim], nominal, 0.01)
    for phase in (0, 0.25, 0.5, 0.75):
        at = np.arange(period * phase, level.size, period).astype(int)
        bits = (level[at] > 0).astype(np.uint8)
        for end in _match(bits, FFSK_SYNC, 0):
            if end >= 32 and np.count_nonzero(np.diff(bits[end - 32 : end - 16])) >= 14:
                return True
    return False


def _train(track: Floats, rate: int) -> int:
    """Count repeated sets of twelve widths without reporting their values."""
    cell = rate / 472.2
    smooth = ndimage.uniform_filter1d(track, max(1, round(0.075 * cell)))
    high = smooth - ndimage.uniform_filter1d(smooth, round(26 * cell))
    best = 0
    for sign in (1, -1):
        on = ndimage.median_filter(sign * high > 1500, 5)
        edges = np.flatnonzero(np.diff(np.r_[False, on, False])).reshape(-1, 2)
        lengths = edges[:, 1] - edges[:, 0]
        edges = edges[(lengths >= 0.2 * cell) & (lengths <= 0.78 * cell)]
        if len(edges) < 52:
            continue
        previous = None
        count = last = 0
        for group in np.split(edges, np.flatnonzero(np.diff(edges[:, 1]) > 1.5 * cell) + 1):
            if len(group) != 13:
                continue
            steps = np.diff(group[:, 1])
            period = float(steps.mean())
            if abs(period / cell - 1) > 0.02 or np.max(abs(steps - period)) > 0.10 * cell:
                continue
            widths = (group[:, 1] - group[:, 0]) / period
            long = widths[1:] > 0.47
            if widths[0] > 0.45 or np.max(abs(widths[1:] - np.where(long, 0.63, 0.30))) > 0.1:
                continue
            first = int(group[0, 1])
            spacing = (first - last) / (24 * period)
            aligned = round(spacing) in (1, 2) and abs(spacing - round(spacing)) < 0.035
            count = (
                count + 1
                if aligned and previous is not None and np.array_equal(previous, long)
                else 1
            )
            last, previous = first, long
            best = max(best, count)
    return best if best >= 4 else 0


def _structures(subject: Channel) -> tuple[int, int]:
    """Measure repetitions across fades and look for FFSK in shorter bursts."""
    if subject.rate_hz < 16_000:
        return 0, 0
    markers = best = 0
    rate = 25_000
    taps = signal.firwin(101, 6000, fs=rate).astype(np.float32)
    for piece in subject.pieces:
        iq = subject.iq[piece]
        if len(iq) < 0.04 * subject.rate_hz:
            continue
        cut = signal.resample_poly(iq, rate, subject.rate_hz)
        if cut.size >= 0.17 * rate:
            track = np.angle(cut[1:] * cut[:-1].conj()) * (rate / (2 * np.pi))
            best = max(best, _train(track, rate))
        narrow = signal.oaconvolve(cut, taps, mode="same")
        width = round(rate * 0.005)
        power = ndimage.uniform_filter1d(abs(narrow) ** 2, width)
        active = power > 5 * np.percentile(power[::width], 10)
        if not active.any():
            active[:] = True
        edges = np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2)
        for start, stop in edges:
            if stop - start < 0.04 * rate:
                continue
            part = narrow[start:stop]
            track = np.angle(part[1:] * part[:-1].conj())
            markers += int(_ffsk(track, rate))
    return markers, best


class Telemetry:
    name = "telemetry"
    version = 4
    scope = "channel"
    needs: tuple[str, ...] = ()
    types = ("wize-ld1200", "pn9-2400", "telemetry-4fsk", "ffsk-3b28", "pulse-12")
    facts: Mapping[str, Fact] = {
        "frames": Fact("", 1, 100_000),
        "bytes": Fact("", 1, 2048),
        "blocks": Fact("", 7, 9),
        "bits": Fact("", 5360, 5360),
        "repeats": Fact("", 4, 100_000),
        "errors": Fact("", 0, 160),
        "check": Fact(words=frozenset({"LDPC and CRC-8", "CRC-16/X-25"})),
    }

    def wants(self, candidate: Candidate) -> bool:
        return 1500 <= candidate.width_hz <= 20_000 and candidate.longest_s >= 0.04

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        meters, frames, errors = [], [], []
        markers, repeats = _structures(subject)
        for burst in _bursts(subject, slow=True, limit_s=2.6):
            if burst.seconds < 0.15:
                continue
            if 0.405 <= burst.seconds <= 0.53:
                for bits in _sample(burst.iq, subject.rate_hz, 2050):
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
                for bits in _sample(burst.iq, subject.rate_hz, 4500):
                    matches = [
                        int(np.count_nonzero(bits[end : end + PATTERN.size] != PATTERN))
                        for end in _match(bits, MARKER, 1)
                        if end + PATTERN.size <= bits.size
                    ]
                    if matches and min(matches) <= 160:
                        errors.append(min(matches))
                        break
            frames.extend(_lengths(burst.iq, subject.rate_hz))
        if markers:
            yield Evidence(
                "ffsk-3b28", Certainty.MEASURED, score_count(markers, 1), {"frames": markers}
            )
        if repeats:
            yield Evidence(
                "pulse-12", Certainty.MEASURED, score_count(repeats, 4), {"repeats": repeats}
            )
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
