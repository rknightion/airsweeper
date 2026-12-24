"""Locate transmissions before gain, clock and frequency estimation."""

import numpy as np
from scipy import ndimage


def spans(iq, rate, *, paging=False):
    """Return non-overlapping cuts with a fixed lead and tail in input samples."""
    left, end = bounds(iq, rate)
    if end > left:
        for a, b in _active(iq[left:end], rate, paging):
            yield left + a, left + b


def bounds(iq, rate):
    """Trim digital padding without removing any receiver noise."""

    def lead(samples):
        for i in range(0, len(samples), rate):
            mask = samples[i : i + rate] != 0
            if mask.any():
                return i + int(mask.argmax())
        return len(samples)

    left = lead(iq)
    if left == len(iq):
        return 0, 0
    return left, len(iq) - lead(iq[::-1])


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
    level = ndimage.median_filter(np.where(live, power, np.inf), 13)
    floor = ndimage.minimum_filter1d(level, 16001 if paging else 2001)
    if paging:
        power = ndimage.uniform_filter1d(power, 5)
    threshold = (2.4 if paging else 1.65) * floor
    active = live & ((power > threshold) | ~np.isfinite(floor))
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

    margin = 20 if paging else 2

    def groups():
        indexes = np.flatnonzero(active)
        runs = np.split(indexes, np.flatnonzero(np.diff(indexes) > 2 * margin + 6) + 1)
        return [run for run in runs if len(run) >= (90 if paging else 2)]

    def until_quiet(gap, low):
        quiet = (level[gap] <= low) | ~live[gap]
        return int(quiet.argmax()) if quiet.any() else quiet.size

    # Once the background leaves the minimum filter, the carrier itself
    # becomes the floor. Hold the acquired threshold until the median level
    # falls back to it. Look both ways in case the recording starts on air.
    # Bound the work to two visits per gap, even on a busy channel.
    runs = groups()
    if not runs:
        yield 0, len(iq)
        return
    for i, run in enumerate(runs):
        low = threshold[run].min()
        left = runs[i - 1][-1] if i else None
        right = runs[i + 1][0] if i + 1 < len(runs) else count
        a, b = run[0], run[-1] + 1
        if a:
            active[a - until_quiet(slice(a - 1, left, -1), low) : a] = True
        active[b : b + until_quiet(slice(b, right), low)] = True

    for span in groups():
        start = max(0, edge(span[0], 1) - margin * ms) if span[0] else 0
        stop = len(iq)
        if span[-1] < count - 1:
            stop = min(stop, edge(span[-1], -1) + margin * ms)
        yield start, stop
