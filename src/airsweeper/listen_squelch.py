"""Read repeated DCS words independently of speech. ETSI TS 103 236 clause 4.2.1."""

from math import ceil, floor, gcd

import numpy as np
from scipy import signal

from airsweeper.detectors.analogue import AUDIO_HZ, DCS_CODES, DCS_RATE, golay_parity

NAME = "dcs"
VERSION = 1
BITS = 23
PERIOD = AUDIO_HZ * BITS / DCS_RATE
WINDOW = ceil(5.1 * PERIOD)


def _codes(ring):
    # A continuous word has no start marker. Rotation or inversion can give
    # more than one named code, so retain all readings with their polarity.
    matches = []
    for inverted in (False, True):
        for shift in range(BITS):
            word = sum((int(ring[(shift + i) % BITS]) ^ inverted) << i for i in range(BITS))
            number = word & 511
            if word >> 9 & 7 != 4 or word >> 12 != golay_parity(word & 4095):
                continue
            matches.append((f"{number:03o}", inverted))
    return sorted(matches, key=lambda pair: (int(pair[0]) not in DCS_CODES, pair[1], pair[0]))


def _window(y):
    low, high = np.percentile(y, (15, 85))
    if not 360 < high - low < 2900:
        return None
    mid = (high + low) / 2
    v = np.clip((y - mid) / ((high - low) / 2), -1, 1)
    # Measure one repetition and fold five words at the measured clock.
    lo, hi = floor(PERIOD / 1.011), ceil(PERIOD / 0.989)
    ref = v[:-hi]
    score = np.correlate(v[lo:], ref, mode="valid")
    lag = lo + int(score.argmax())
    if score.max() < 0.68 * (ref @ ref):
        return None
    grid = np.arange(5 * BITS) * (lag / BITS)
    sampled = v[np.rint(grid + np.arange(12)[:, None] * lag / (12 * BITS)).astype(int)]
    levels = sampled[np.abs(sampled).mean(1).argmax()].reshape(-1, BITS)
    hard = levels > 0
    reference = hard.sum(axis=0) >= 3
    if np.count_nonzero(np.all(hard == reference, axis=1)) < 4 or not 4 <= reference.sum() <= 19:
        return None
    codes = _codes(reference)
    if not codes:
        return None
    return float(mid), AUDIO_HZ * BITS / lag, codes


def read(iq, rate, mode="dcs"):
    """Return one row per run, with times relative to this cut and no audio."""
    if mode != NAME or rate < AUDIO_HZ:
        raise ValueError("DCS needs a channel at 8000 samples a second or more")
    if len(iq) < 0.9 * rate:
        return [], (0, 0)
    factor = gcd(AUDIO_HZ, rate)
    x = signal.resample_poly(np.asarray(iq, np.complex64), AUDIO_HZ // factor, rate // factor)
    fm = np.angle(x[1:] * x[:-1].conj()) * (AUDIO_HZ / (2 * np.pi))
    y = signal.sosfilt(signal.butter(5, 165, fs=AUDIO_HZ, output="sos"), fm)
    groups = []
    for start in range(0, len(y) - WINDOW + 1, round(PERIOD)):
        hit = _window(y[start : start + WINDOW])
        if hit is None:
            continue
        offset, baud, codes = hit
        if not groups or start - groups[-1][-1][0] > WINDOW or codes != groups[-1][-1][3]:
            groups.append([])
        groups[-1].append((start, offset, baud, codes))
    rows = []
    for group in groups:
        first = group[0][0]
        end = group[-1][0] + WINDOW
        codes = group[0][3]
        offset = round(float(np.median([v[1] for v in group])))
        baud = round(float(np.median([v[2] for v in group])), 2)
        power = float(np.mean(np.abs(x[first:end]) ** 2))
        fields = {
            "type": "DCS",
            "dcs_code": codes[0][0],
            "inverted": codes[0][1],
            "alternatives": [{"code": v, "inverted": inv} for v, inv in codes[1:]],
            "decoder": NAME,
            "decoder_version": VERSION,
            "width_hz": 8000,
            "level_db": round(10 * np.log10(max(power, 1e-15)), 2),
            "duration_s": (end - first) / AUDIO_HZ,
            "measurements": [
                {"name": "bit_rate", "value": baud, "unit": "bit/s"},
                {"name": "offset", "value": offset, "unit": "Hz"},
            ],
        }
        rows.append((first / AUDIO_HZ, "four matching Golay (23,12) words", fields))
    return rows, (len(rows), 0)
