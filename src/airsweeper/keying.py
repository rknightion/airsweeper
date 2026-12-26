"""Count repeated keying without returning the key sequence.

Slow timing uses ITU-R M.1677-1. A pulse-width remote must repeat all 24
symbols and the long separating pulse. Neither has an error check.
"""

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import uniform_filter1d


@dataclass(frozen=True)
class Counts:
    repeats: int = 0
    morse: int = 0
    remote: int = 0


def _morse(mark, space) -> bool:
    # Require several distinct letters and a mix of short and long marks.
    unit = float(np.percentile(mark, 20))
    if not 0.009 <= unit <= 2.1:
        return False
    lengths = np.rint(mark / unit)
    gaps = np.rint(space[:-1] / unit)
    if set(lengths) != {1, 3} or 3 not in gaps or not set(gaps) <= {1, 3}:
        return False
    if np.any(abs(mark / unit - lengths) > 0.28) or np.any(abs(space[:-1] / unit - gaps) > 0.28):
        return False
    letters = np.split(lengths, np.flatnonzero(gaps == 3) + 1)
    # ITU-R M.1677-1, international alphabet and digits only.
    valid = {
        ".-",
        "-...",
        "-.-.",
        "-..",
        ".",
        "..-.",
        "--.",
        "....",
        "..",
        ".---",
        "-.-",
        ".-..",
        "--",
        "-.",
        "---",
        ".--.",
        "--.-",
        ".-.",
        "...",
        "-",
        "..-",
        "...-",
        ".--",
        "-..-",
        "-.--",
        "--..",
        "-----",
        ".----",
        "..---",
        "...--",
        "....-",
        ".....",
        "-....",
        "--...",
        "---..",
        "----.",
    }
    return (
        2 <= len(letters) <= 12
        and space[-1] >= 6 * unit
        and all(
            "".join("." if element == 1 else "-" for element in letter) in valid
            for letter in letters
        )
    )


def _remote(mark, space) -> bool:
    if len(mark) != 25:
        return False
    unit = float(np.median((mark[:-1] + space[:-1]) / 4))
    if not 0.00015 <= unit <= 0.002 or not 22 <= space[-1] / unit <= 40:
        return False
    a, b = mark[:-1] / unit, space[:-1] / unit
    return bool(
        np.all(abs(a + b - 4) < 0.8)
        and np.all(abs(abs(a - b) - 2) < 0.85)
        and abs(mark[-1] / unit - 1) < 0.55
    )


def intervals(mark, space, resolution: float) -> Counts:
    """Compare three consecutive copies including the inter-word gap."""
    repeats = morse = remote = 0
    # The end of a word is the longest space. Try only those boundaries.
    longer = (space >= 2 * mark) & (space >= 0.004)
    for width in range(4, min(64, len(mark) // 3) + 1):
        ends = (
            np.flatnonzero(longer[2 * width :] & longer[width:-width] & longer[: -2 * width])
            + 2 * width
        )
        ends = ends[ends >= 3 * width - 1]
        for lag in (width, 2 * width):
            ends = ends[
                abs(space[ends] - space[ends - lag])
                <= np.maximum(resolution, 0.2 * space[ends - lag])
            ]
        for end in ends:
            i = end + 1 - 3 * width
            a = mark[i : end + 1].reshape(3, width)
            b = space[i : end + 1].reshape(3, width)
            if (
                min(a.min(), b.min()) < 2 * resolution
                or a.max() < 1.6 * a.min()
                or b[0, -1] < 1.5 * b[0, :-1].max()
            ):
                continue
            if np.any(np.ptp(a, axis=0) > np.maximum(resolution, 0.2 * a[0])) or np.any(
                np.ptp(b, axis=0) > np.maximum(resolution, 0.2 * b[0])
            ):
                continue
            m = a.mean(axis=0)
            s = b.mean(axis=0)
            repeats += 1
            morse += int(_morse(m, s))
            remote += int(_remote(m, s))
    return Counts(repeats, morse, remote)


def read(envelope, rate_hz: float, *, slow: bool = False) -> Counts:
    """Read a non-negative channel envelope with a fast or slow timing grid."""
    stride = max(1, round(rate_hz * 0.001)) if slow else 1
    x = uniform_filter1d(envelope, stride)[::stride] if slow else envelope
    if len(x) < 32:
        return Counts()
    floor, top = np.percentile(x, [5, 99.9])
    if top <= floor * 2:
        return Counts()
    edges = np.diff((x > (floor + top) * 0.5).astype(np.int8))
    start = np.flatnonzero(edges == 1)
    end = np.flatnonzero(edges == -1)
    if len(start) < 13 or not len(end):
        return Counts()
    end = end[int(end[0] < start[0]) : len(start)]
    n = min(len(end), len(start) - 1)
    scale = stride / rate_hz
    mark = (end[:n] - start[:n]) * scale
    space = (start[1 : n + 1] - end[:n]) * scale
    return intervals(mark, space, scale)
