"""Private AX.25 frames from a single baseband channel, AX.25 v2.2 section 3."""

import numpy as np
from scipy import signal

from airsweeper.detectors import hdlc

NAME = "ax25"
VERSION = 2
MODES = ("ax25",)


def fields(raw: bytes, speed: int) -> dict | None:
    """Decode the checked inner frame, excluding flags, bit stuffing and FCS."""
    packet = hdlc.parse_ax25(raw)
    if not packet:
        return None
    source, destination, *path = packet.path.split(">")
    ctrl = packet.control
    kind = "I" if not ctrl & 1 else "S" if ctrl & 3 == 1 else "UI" if ctrl & 0xEF == 3 else "U"
    result = {
        "frame_hex": raw.hex(),
        "layout": "AX.25 from destination to information, FCS removed",
        "type": kind,
        "speed": speed,
        "source": source,
        "destination": destination,
        "path": path,
        "repeated": [bool(raw[20 + 7 * i] & 128) for i in range(len(path))],
        "destination_c": bool(raw[6] & 128),
        "source_c": bool(raw[13] & 128),
        "control": ctrl,
        "pid": packet.pid,
        "poll_final": bool(ctrl & 16),
        "info_hex": packet.info.hex(),
        "aprs": packet.aprs,
    }
    if kind in ("I", "S"):
        result["receive_sequence"] = ctrl >> 5
        if kind == "I":
            result["send_sequence"] = ctrl >> 1 & 7
        else:
            result["supervisory"] = ("RR", "RNR", "REJ", "SREJ")[ctrl >> 2 & 3]
    if packet.pid == 0xF0 and packet.info.isascii():
        result["text"] = packet.info.decode("ascii")
    return result


def blocks(iq, rate):
    """Four-second centres with enough overlap for the slowest FM frame."""
    if rate < 24000 or iq.ndim != 1:
        raise ValueError("expected one packet channel at 24 kS/s or more")
    taps = signal.firwin(81, 9500, fs=rate).astype("f4")
    for start in range(0, len(iq), 4 * rate):
        left = max(start - rate // 4, 0)
        part = iq[left : start + 8 * rate]
        if part.size < rate // 80:
            continue
        z = signal.oaconvolve(part, taps, mode="same")
        hz = np.angle(z[1:] * z[:-1].conj()) * (rate / (2 * np.pi))
        yield left, start, np.clip(hz, -10000, 10000)


def distinct(hits, rate):
    """Collapse alternative symbol timings, retaining repeated transmissions."""
    last = {}
    for sample, speed, raw in sorted(hits):
        if sample - last.get(raw, -rate) < rate * 0.004:
            continue
        decoded = fields(raw, speed)
        if decoded:
            last[raw] = sample
            yield sample / rate, decoded


def _hf(iq, rate):
    """SSB centred between the 1600 and 1800 Hz tones. Allow 13 s for a stuffed frame."""
    if iq.size < rate * 0.45:
        return
    # The wanted IQ is within 300 Hz of centre. Reject images before
    # reducing the sample rate and translating it to real audio.
    common = np.gcd(rate, 6000)
    down = rate // common
    taps = signal.firwin(6 * down + 1, 0.5 / down).astype("f4")
    for start in range(0, iq.size, 30 * rate):
        left = max(0, start - rate // 4)
        part = iq[left : start + 43 * rate]
        base = signal.resample_poly(part, 6000 // common, down, window=taps)
        audio = (base * np.exp(2j * np.pi * 1700 / 6000 * np.arange(base.size))).real.astype("f4")
        for bits in hdlc.afsk(audio, 6000, 300, [(0, audio.size)]):
            for at, _, raw in hdlc.frames(bits, 17, 400):
                sample = left + round(at * rate / 300)
                if start <= sample < start + 30 * rate:
                    yield sample, 300, raw


def read(iq, rate, mode="ax25"):
    if mode not in MODES:
        raise ValueError("expected ax25")
    hits = []
    for left, start, hz in blocks(iq, rate):
        for baud in (1200, 4800, 9600):
            step = rate / baud
            if baud == 1200:
                streams = hdlc.afsk(hz, rate, baud, [(0, hz.size)])
            else:
                # The 4 s lookahead covers 1200 baud. At higher rates a
                # maximally stuffed frame needs just under 4000 bits.
                end = start - left + 4 * rate + round(4000 * step)
                values = hdlc.direct(hz[:end], step)
                streams = map(
                    hdlc.Packet9600.unscramble, hdlc.slices(values, [(0, values.size)], step)
                )
            for bits in streams:
                for at, _, raw in hdlc.frames(bits, 17, 400):
                    sample = left + round(at * step)
                    if start <= sample < start + 4 * rate:
                        hits.append((sample, baud, raw))
    hits.extend(_hf(iq, rate))
    for delay, item in distinct(hits, rate):
        yield delay, "AX.25 FCS and addresses", item
