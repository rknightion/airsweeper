"""100 Bd Sigfox uplink, public header only. See Renard spec, uplink framing.

The FFT bank spans the 192 kHz RC1 uplink band. A preamble alone is not a
packet. Undo the replica code and verify the complete radio CRC before export.
"""

import warnings
from binascii import crc_hqx

import numpy as np
from scipy import fft, ndimage, signal

from airsweeper.detectors.srd import SIGFOX_STARTS

NAME = "listen_sigfox"
VERSION = 2
_LIMIT = 128
SAME_PACKET_SECONDS = 0.03
SAME_CARRIER_HZ = 90
MODES = ("sigfox",)
_STARTS = {start.tobytes(): i for i, start in enumerate(SIGFOX_STARTS)}


def _check(bits, index):
    copy, kind = divmod(index, 5)
    size = (8, 9, 12, 16, 20)[kind] + 2
    if len(bits) < 8 * size:
        return None
    body = bits[: size * 8].copy()
    if copy:
        for i in range(len(body)):
            if i and copy == 1:
                body[i] ^= body[i - 1]
            if i >= 2:
                body[i] ^= body[i - 2]
    frame = np.packbits(body).tobytes()
    if crc_hqx(frame[:-2], 0) ^ 0xFFFF != int.from_bytes(frame[-2:], "big"):
        return None
    device = frame[2:6][::-1].hex()
    return {
        "copy": copy + 1,
        "frame_class": "ABCDE"[kind],
        "flags": frame[0] >> 4,
        "sequence": int.from_bytes(frame[:2], "big") & 4095,
        "device": device,
        "header_hex": frame[:6].hex(),
        "symbol_rate": 100,
        "mac_checked": False,
        "parties": [{"scheme": "sigfox", "value": device, "role": "sender"}],
    }


def _decode(samples):
    # At ten samples per symbol, squaring removes DBPSK's half turns.
    x = ndimage.uniform_filter1d(samples, 7)
    turn = x[10:] * x[:-10].conj()
    residual = np.angle(np.sum(turn**2)) / 2
    steps = (turn * np.exp(-1j * residual)).real
    for phase in range(10):
        bits = (steps[phase::10] > 0).astype("u1")
        stream = bits.tobytes()
        pos = 0
        while (at := stream.find(b"\x01\x00" * 6, pos)) >= 0:
            pos = at + 1
            if (index := _STARTS.get(stream[at : at + 24])) is None:
                continue
            if fields := _check(bits[at + 24 :], index):
                yield (at * 10 + phase - 85) / 1000, residual * 100 / (2 * np.pi), fields


def _candidates(score, rate, stats):
    peaks = ndimage.maximum_filter(score, (23, 15), mode=("nearest", "wrap"))
    mask = (score == peaks) & (score > 3)
    raw = int(mask.sum())
    # A steady line can have the same maximum in every 40 ms row and
    # several adjacent bins. Count each connected plateau only once.
    hz = fft.fftfreq(score.shape[1], 1 / rate)
    mask[:, abs(hz) > min(96000, rate / 2 - 500)] = False
    labels, count = ndimage.label(mask, np.ones((3, 3), dtype=bool))
    if stats is not None:
        stats.update(raw_candidates=raw, candidates=count, limit_reached=count > _LIMIT)
    if count > _LIMIT:
        warnings.warn(
            f"Sigfox candidate limit reached, checking {_LIMIT} of {count} peaks",
            RuntimeWarning,
            stacklevel=3,
        )
    # Pick a real peak even for a stepped ridge. A bounding box centre
    # could fall between peaks or outside the search band.
    rows, cols = np.nonzero(mask)
    _, indices = np.unique(labels[rows, cols], return_index=True)
    order = np.argsort(-score[rows[indices], cols[indices]])
    return [(int(rows[i]), int(cols[i])) for i in indices[order[:_LIMIT]]], count > _LIMIT


def read(iq, rate, mode, *, stats=None):
    if mode not in MODES:
        raise ValueError("unknown uplink mode")
    if rate < 1000 or len(iq) < rate:
        return
    if rate % 25:
        iq = signal.resample_poly(iq, 250000, rate)
        rate = 250000
    n = rate // 25
    blocks = np.pad(iq, (0, -len(iq) % n)).reshape(-1, n)
    spectrum = fft.fft(blocks.astype("c8"), axis=1)
    power = abs(spectrum) ** 2
    # Compare a 125 Hz by 320 ms patch with its neighbours, suppressing
    # simultaneous broadband pulses and continuous lines.
    strength = ndimage.uniform_filter(power, (8, 5), mode=("nearest", "wrap"))
    floor = ndimage.uniform_filter1d(strength, 61, axis=1, mode="wrap")
    score = strength / np.maximum(floor, 1e-15)
    # With no background noise, float32 FFT round-off creates spurious peaks.
    score[strength < max(np.median(power) * 4, strength.max() * 1e-12)] = 0
    candidates, limited = _candidates(score, rate, stats)
    found = []
    for row, col in candidates:
        hz = 25 * (col if col < n // 2 else col - n)
        start = max(0, row - 60)
        chunk = spectrum[start : row + 61, (col + np.r_[0:20, -20:0]) % n]
        x = fft.ifft(chunk, axis=1).ravel()
        for delay, offset, fields in _decode(x):
            at = max(0, start * 0.04 + delay)
            carrier = round(hz + offset)
            if any(
                abs(t - at) < SAME_PACKET_SECONDS and abs(f - carrier) < SAME_CARRIER_HZ
                for t, f, _ in found
            ):
                continue
            fields.update(
                offset_hz=carrier,
                candidate_limit_reached=limited,
                measurements=[{"name": "carrier_offset", "unit": "Hz", "value": carrier}],
            )
            found.append((at, carrier, fields))
    for t, _, fields in sorted(found, key=lambda row: row[:2]):
        yield float(t), "Sigfox CRC-16", fields
