"""Locate transmissions before gain, clock and frequency estimation."""

import numpy as np
from scipy import ndimage


def spans(iq, rate, *, paging=False):
    """Return non-overlapping cuts with a fixed lead and tail in input samples."""
    if not len(iq):
        return

    # The caller may pad either end of a capture with digital silence.
    def lead(samples):
        for i in range(0, len(samples), rate):
            mask = samples[i : i + rate] != 0
            if mask.any():
                return i + int(mask.argmax())
        return len(samples)

    left = lead(iq)
    if left == len(iq):
        return
    end = len(iq) - lead(iq[::-1])
    for a, b in _active(iq[left:end], rate, paging):
        yield left + a, left + b


def _active(iq, rate, paging):
    ms = max(1, round(rate / 1000))
    count = len(iq) // ms
    if count < 20:
        if len(iq):
            yield 0, len(iq)
        return
    # Estimate the local background on a millisecond grid. Exclude file
    # padding from the estimate, including long stretches of digital zero.
    blocks = iq[: count * ms].reshape(count, ms)
    power = np.concatenate(
        [(abs(blocks[i : i + 1000]) ** 2).mean(1) for i in range(0, count, 1000)]
    )
    live = power > 0
    if not live.any():
        return
    floor = ndimage.median_filter(np.where(live, power, np.inf), 13)
    floor = ndimage.minimum_filter1d(floor, 16001 if paging else 2001)
    if paging:
        power = ndimage.uniform_filter1d(power, 5)
    active = live & ((power > (2.4 if paging else 1.65) * floor) | ~np.isfinite(floor))
    # A capture can begin and end on a carrier with no background.
    if not active.any() or (paging and active.sum() < 90):
        yield 0, len(iq)
        return

    def edge(i, sign):
        # Align to the sample with the largest local power step. The
        # millisecond grid itself moves when silence precedes the call.
        radius = 9 if paging else 3
        a = max(0, (i - radius) * ms)
        b = min(len(iq), (i + 1 + radius) * ms)
        p = ndimage.uniform_filter1d(abs(iq[a:b]) ** 2, ms)
        return a + int(np.argmax(sign * (p[ms:] - p[:-ms]))) + ms // 2

    indexes = np.flatnonzero(active)
    margin = 20 if paging else 2
    for span in np.split(indexes, np.flatnonzero(np.diff(indexes) > 2 * margin + 6) + 1):
        if len(span) < (90 if paging else 2):
            continue
        start = max(0, edge(span[0], 1) - margin * ms)
        stop = min(len(iq), edge(span[-1], -1) + margin * ms)
        yield start, stop
