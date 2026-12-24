"""Offline short-range packet export. Only octets covered by the stated check."""

import numpy as np
from scipy import ndimage

from airsweeper.channel import Channel
from airsweeper.detectors import srd
from airsweeper.listen_bursts import spans as transmissions
from airsweeper.model import Candidate, Span

NAME = "listen_srd"
VERSION = 3
MODES = {
    "cc-50000": ("CRC-16/CMS", "unwhitened length, body, big-endian CRC", 1),
    "fhss-23000": ("CRC-16/ARC", "58 octets, little-endian CRC", 0),
    "e9ca": ("CRC-16/CMS", "unwhitened length, body, big-endian CRC", 1),
    "cc-76800": ("CRC-16/CMS", "unwhitened length, body, big-endian CRC", 1),
    "si443x": ("CRC-16/BUYPASS", "post-sync body, big-endian CRC", 0),
    "paired-fsk": ("CRC-16/IBM-3740", "length, body, little-endian CRC", 1),
    "paired-2400": ("sum8", "11 octets, modulo 256 sum", 0),
    "v23-kermit": ("CRC-16/KERMIT", "8N1 body, little-endian CRC", 0),
}


def _telemetry_bursts(x, rate):
    # A nearby short packet can exceed the power of the sensor by 20 dB.
    # Estimate the floor in quarter-millisecond blocks before calculating
    # phase, and bridge brief dips between the lower tone and the data.
    step = max(1, round(rate / 4000))
    count = len(x) // step
    if not count or len(x) < 0.085 * rate:
        return
    power = (abs(x[: count * step]) ** 2).reshape(count, step).mean(axis=1)
    floor = np.percentile(power, 10)
    # A clip can contain only the constant-envelope transmission.
    if floor:
        low, high = np.percentile(abs(x[::step]) ** 2, [10, 90])
        if high < 2 * low:
            floor = 0.0
    threshold = max(2 * floor, 1e-10 * power.max())
    active = ndimage.maximum_filter1d(power > threshold, 13)
    edges = np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2)
    for first, stop in edges:
        # 40 carrier chips, 32 preamble chips and 144 Manchester chips.
        if (stop - first) * step < 0.085 * rate:
            continue
        # The maximum filter added six blocks per side. Retain one for timing.
        a = (first + 5) * step if first else 0
        b = (stop - 5) * step if stop < count else len(x)
        iq = x[a:b]
        track = np.angle(iq[1:] * iq[:-1].conj()) * (rate / (2 * np.pi))
        low, high = np.percentile(track[::5], [20, 85])
        # The two tones are 60 kHz apart. A shifted copy that wraps
        # around Nyquist can also give a valid, inverted bit stream.
        if abs(high - low - 60000) > 15000 or abs(high + low) > 50000:
            continue
        yield srd._Burst(iq, track.astype(np.float64), len(iq) / rate, float(a / rate))


def bursts(iq, rate, mode):
    """Enumerate on-air spans without the survey sampling cap."""
    if len(iq) < rate * 0.002:
        return
    if mode == "telemetry-crc8":
        yield from _telemetry_bursts(np.asarray(iq, dtype=np.complex64), rate)
        return
    spans = (Span(0, len(iq) / rate),)
    candidate = Candidate(0, -rate // 2, rate // 2, 0, 1, 1, 1, spans)
    x = np.asarray(iq, np.complex64)
    noise = float(np.percentile(abs(x[:: max(1, rate // 10000)]) ** 2, 10))
    # A carrier filling the cut has no quiet samples to estimate its floor.
    if noise and np.percentile(abs(x[:: max(1, rate // 10000)]) ** 2, 90) < 2 * noise:
        noise = 0.0
    limit = 0.25 * rate
    if mode == "paired-2400":
        # The matched filters cover tones at ±63.5 kHz with a 24 kHz
        # bandwidth. Both centres lie beyond a quarter of the 250 kHz bank.
        limit = max(limit, 63_500 + 12_000)
        # In digital silence the background gate otherwise compares against
        # zero. Round-off in the moving average can then join separate bursts.
        noise = max(noise, 1e-12 * float(np.max(abs(x))) ** 2)
    channel = Channel(candidate, rate, x, spans, noise)
    narrow = mode in {"mbus-2400", "mbus-n-b", "v23-kermit", "wize-ld1200"}
    pad = {"paired-fsk": 0.001, "paired-2400": 0.001, "mbus-n-b": 0.003}.get(mode)
    bursts = srd._bursts(
        channel, slow=narrow, background=bool(pad), pad_s=pad or 0.00015, maximum=None
    )
    for burst in sorted(bursts, key=lambda b: b.start_s):
        if np.median(abs(burst.track)) > limit:
            continue
        yield burst


def frames(iq, rate, mode):
    if mode == "cc-50000":
        from airsweeper.detectors import cc50

        if rate >= 125000 and len(iq) >= 0.002 * rate:
            for a, b in cc50._ranges(iq, rate):
                for frame in cc50._packets(iq[a:b], rate):
                    yield float(a / rate + frame.onset / cc50.RATE), frame, float(cc50.RATE)
        return
    if mode == "e9ca":
        for a, b in transmissions(iq, rate):
            for t, frame, baud in _fixed_frames(iq[a:b], rate, mode):
                yield a / rate + t, frame, baud
        return
    yield from _fixed_frames(iq, rate, mode)


def _fixed_frames(iq, rate, mode):
    for burst in bursts(iq, rate, mode):
        seen = set()
        for spec in srd.MODES:
            if spec.type != mode or burst.track.size < 70 * rate / spec.baud:
                continue
            for frame, baud in srd._fixed(burst, rate, spec):
                if not frame.checked or not frame.wire:
                    continue
                lead = burst.lead_s if spec.name in {"Paired", "Sum8", "NB", "CC"} else 0
                delay = max(0.0, burst.start_s - lead + frame.onset / baud)
                key = round(delay * rate), frame.wire
                if key not in seen:
                    seen.add(key)
                    yield float(delay), frame, float(baud)
        if mode == "zwave" and not seen and (retry := srd._r2_retry(burst, rate)):
            yield burst.start_s, retry, float(srd.R2.baud)


def read(iq, rate, mode):
    check, layout, skip = MODES[mode]
    for delay, frame, baud in frames(iq, rate, mode):
        b = frame.wire
        start = skip
        if mode == "si443x" and frame.mode == "length":
            start = 5
        end = -1 if mode == "paired-2400" else -2
        data = {
            "layout": layout,
            "frame_hex": b.hex(),
            "variant": frame.mode,
            "symbol_rate": baud,
            "body_hex": b[start:end].hex(),
            "body_length": len(b[start:end]),
            "check_hex": b[end:].hex(),
        }
        if start:
            data["length"] = b[start - 1]
        if start == 5:
            data.update(
                header_hex=b[:4].hex(), layout="four header octets, length, body, big-endian CRC"
            )
        yield delay, check, data
