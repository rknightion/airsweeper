"""Checked words from a weak POCSAG batch, without inferring a page."""

import numpy as np
from scipy import ndimage, signal

NAME = "pocsag-512-batch"
VERSION = 1
MODES = (NAME,)


def read(iq, rate, mode):
    if mode not in MODES:
        raise ValueError("expected pocsag-512-batch")
    yield from exact_batches(iq, rate)


def exact_batches(iq, rate):
    """ITU-R M.584. Preserve only uncorrected words and their places in one batch."""
    from airsweeper.detectors.paging import Pocsag, _repair

    if rate < 12000:
        raise ValueError("512 baud paging requires at least 12 kS/s")
    fs = 48000
    period = fs / 512
    sync = np.array([int(c) for c in Pocsag.SYNC], np.int8) * 2 - 1
    previous = -1.0
    for base in range(0, len(iq), 4 * rate):
        first = max(0, base - rate // 50)
        x = signal.resample_poly(iq[first : base + 6 * rate], fs, rate)
        if x.size < 544 * period:
            continue
        candidates = []
        for deviation in (3800, 3300, 4000):
            tone = np.exp(2j * np.pi * deviation / fs * np.arange(x.size)).astype("c8")
            hi, lo = (
                abs(ndimage.uniform_filter1d(x * wave, 35)) ** 2 for wave in (tone.conj(), tone)
            )
            difference = ndimage.uniform_filter1d(hi - lo, 32)
            power = ndimage.uniform_filter1d(hi + lo, 32)
            soft = difference / np.maximum(power, 1e-20)
            size = x.size - round(31 * period)
            score = sum(
                sign * soft[j : j + size]
                for sign, j in zip(sync, np.rint(np.arange(32) * period).astype(int), strict=True)
            )
            for peak in signal.find_peaks(abs(score), height=11, distance=2000)[0]:
                starts = np.arange(peak - 48, peak + 49, 3)
                starts = starts[(starts >= 0) & (starts + 543 * period < x.size - 1)]
                if not starts.size:
                    continue
                bits = (
                    soft[np.rint(starts[:, None] + np.arange(544) * period).astype(int)]
                    * np.sign(score[peak])
                    > 0
                )
                errors = np.count_nonzero(bits[:, :32] != (sync > 0), axis=1)
                for index in np.flatnonzero(errors <= 1):
                    rows = bits[index, 32:].astype("u1").reshape(16, 32)
                    fixed, valid = _repair(rows)
                    valid &= (rows == fixed).all(axis=1)
                    if valid.sum() < 4 + errors[index] or len(np.unique(rows[valid], axis=0)) < 2:
                        continue
                    at = int(starts[index])
                    if not base / rate <= first / rate + at / fs < (base + 4 * rate) / rate:
                        continue
                    words = np.packbits(rows, axis=1).view(">u4").ravel()
                    candidates.append((at, int(valid.sum()), int(errors[index]), words, valid))
        claimed = []
        events = []
        for at, n, errors, words, valid in sorted(
            candidates, key=lambda item: (-item[1], item[2], item[0])
        ):
            if any(abs(at - other) < period for other in claimed):
                continue
            freq, power = signal.welch(x[at : at + 51000], fs, nperseg=1024, return_onesided=False)
            if min(power[abs(freq - f) <= 1500].sum() for f in (-3800, 3800)) < 0.02 * power.sum():
                continue
            claimed.append(at)
            events.append(
                (
                    first / rate + at / fs,
                    "BCH and even parity",
                    {
                        "type": "batch",
                        "speed": 512,
                        "sync_errors": errors,
                        "valid_words": n,
                        "words": [
                            {"index": int(k), "word_hex": f"{int(words[k]):08x}"}
                            for k in np.flatnonzero(valid)
                        ],
                    },
                )
            )
        for event in sorted(events):
            if event[0] - previous >= 1 / 512:
                previous = event[0]
                yield event
