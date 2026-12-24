"""Offline short-range packet export. Only octets covered by the stated check."""

import numpy as np

from airsweeper.channel import Channel
from airsweeper.detectors import srd
from airsweeper.model import Candidate, Span

NAME = "listen_srd"
VERSION = 2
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


def bursts(iq, rate, mode):
    """Enumerate on-air spans without the survey sampling cap."""
    if len(iq) < rate * 0.002:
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
