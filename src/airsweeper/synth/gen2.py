"""Synthetic Gen2 reader Query for a passive envelope test. See GS1 Gen2 v2, clause 6."""

from collections.abc import Sequence

import numpy as np
from scipy.signal import hilbert, resample_poly

from airsweeper.synth.base import IQ, Generator, unit

RATE = 2_000_000


def query(
    tari_us: float,
    modulation: str,
    *,
    damaged: bool = False,
    trcal_tari: float = 4.0,
    data: str = "10000000000000000",
) -> IQ:
    word = (9 << 17) ^ (int(data, 2) << 5)
    while word >= 32:
        word ^= 0b101001 << (word.bit_length() - 6)
    bits = data + f"{word ^ int(damaged):05b}"
    tari = round(8 * tari_us)
    one = round(1.75 * tari)
    return pie(
        [tari / 8, (tari + one) / 8, round(trcal_tari * tari) / 8]
        + [(one if bit == "1" else tari) / 8 for bit in bits],
        width_us=0.4 * tari / 8,
        modulation=modulation,
    )


def pie(intervals_us: Sequence[float], width_us: float, modulation: str = "DSB") -> IQ:
    """Render explicit PIE intervals, with a delimiter and CW on both sides."""
    # Generate at 8 MS/s before modelling the receiver filter.
    width = round(8 * width_us)
    levels = [1.0] * 800 + [0.0] * 100
    sign = 1
    for interval in intervals_us:
        n = round(8 * interval)
        if modulation == "PR-ASK":
            sign = -sign
        levels.extend([float(sign)] * (n - width) + [0.0] * width)
    x = np.array(levels + [1.0] * 800)
    if modulation == "SSB":
        x = hilbert(x)
    return resample_poly(x, 1, 4).astype(np.complex64)


def query_train(
    packet: IQ, seconds: float, rng: np.random.Generator, period_s: float = 0.004
) -> IQ:
    """Put generated Queries among CW intervals with varying pauses between rounds."""
    count = round(seconds * RATE)
    period = round(period_s * RATE)
    out = np.zeros(count, np.complex64)
    for start in range(0, count, round(0.088 * RATE)):
        end = min(count, start + round(0.034 * RATE))
        out[start:end] = 1
        at = start + round(0.002 * RATE)
        while at + len(packet) <= end:
            out[at : at + len(packet)] = packet
            # Time outside the Query depends on the rest of the inventory round.
            at += max(1, len(packet), round(period * rng.uniform(0.8, 1.2)))
    return unit(out) if out.any() else out


def _make(rng: np.random.Generator, seconds: float) -> IQ:
    tari = float(rng.choice([6.25, 10.0, 12.5, 20.0, 25.0]))
    modulation = str(rng.choice(["DSB", "PR-ASK"]))
    # Public command fields only. There are no tag responses or identities.
    data = f"10000{rng.integers(1 << 12):012b}"
    packet = query(tari, modulation, trcal_tari=float(rng.uniform(3.5, 6.5)), data=data)
    return query_train(packet, seconds, rng, float(rng.uniform(0.003, 0.006)))


GENERATORS = (Generator("rfid-uhf", RATE, 500_000, (865_000_000, 868_000_000), _make),)
