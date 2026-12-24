"""Private AX.25 frames from a single baseband channel, AX.25 v2.2 section 3."""

import numpy as np
from scipy import signal

from airsweeper.detectors import hdlc

NAME = "ax25"
VERSION = 1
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
    """Four-second centres with enough overlap for the slowest complete frame."""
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


def read(iq, rate, mode="ax25"):
    if mode not in MODES:
        raise ValueError("expected ax25")
    hits = []
    for left, start, hz in blocks(iq, rate):
        for baud in (1200, 9600):
            step = rate / baud
            values = (
                hdlc.tones(hz, rate, 1200, 2200, baud) if baud == 1200 else hdlc.smooth(hz, step)
            )
            if values is None:
                continue
            for bits in hdlc.slices(values, [(0, values.size)], step):
                if baud == 9600:
                    bits = hdlc.Packet9600.unscramble(bits)
                for at, _, raw in hdlc.frames(bits, 17, 400):
                    sample = left + round(at * step)
                    if start <= sample < start + 4 * rate:
                        hits.append((sample, baud, raw))
    for delay, item in distinct(hits, rate):
        yield delay, "AX.25 FCS and addresses", item
