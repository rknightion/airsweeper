"""Read DVB-T transmission parameters only. ETSI EN 300 744 §§4.5-4.6."""

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import fft

# Table 8 repeats the 2K pilot grid four times in 8K.
_TONES = np.array(
    [34, 50, 209, 346, 413, 569, 595, 688, 790, 901, 1073, 1219, 1262, 1286, 1469, 1594, 1687]
)
# Table 7, with the final edge shared by successive segments.
_PILOTS = np.array(
    [
        0,
        48,
        54,
        87,
        141,
        156,
        192,
        201,
        255,
        279,
        282,
        333,
        432,
        450,
        483,
        525,
        531,
        618,
        636,
        714,
        759,
        765,
        780,
        804,
        873,
        888,
        918,
        939,
        942,
        969,
        984,
        1050,
        1101,
        1107,
        1110,
        1137,
        1140,
        1146,
        1206,
        1269,
        1323,
        1377,
        1491,
        1683,
    ]
)
_RATES = ("1/2", "2/3", "3/4", "5/6", "7/8")


@dataclass(frozen=True, slots=True)
class Signalling:
    mode: str
    guard: int
    code_rate: str
    cell: int | None
    blocks: int


def _blocks(bits: str, mode: str, guard: int) -> Signalling | None:
    frames: dict[int, str] = {}
    for sync in ("0011010111101110", "1100101000010001"):
        i = bits.find(sync)
        while 0 <= i <= len(bits) - 67:
            frame = bits[i : i + 67]
            if (
                int(frame[16:22], 2) in (23, 31, 33)
                and frame[23] == sync[0]
                and int(frame[29:32], 2) < len(_RATES)
                and (32 >> int(frame[35:37], 2)) == guard
                and int(frame[37:39], 2) == int(mode == "8k")
            ):
                word = int(frame, 2)
                while word.bit_length() > 14:
                    word ^= 0x4377 << (word.bit_length() - 15)
                if word == 0:
                    frames[i] = frame
            i = bits.find(sync, i + 1)
    if not frames:
        return None
    first = frames[min(frames)]
    cell = None
    for i, frame in frames.items():
        other = frames.get(i + 68)
        if (
            other
            and frame[23] == "0"
            and int(frame[16:22], 2) >= 31
            and int(other[22:24], 2) == int(frame[22:24], 2) + 1
            and frame[16:22] == other[16:22]
            and frame[24:39] == other[24:39] == first[24:39]
        ):
            cell = int(frame[39:47] + other[39:47], 2)
            break
    return Signalling(mode, guard, _RATES[int(first[29:32], 2)], cell, len(frames))


def read(
    iq: NDArray[np.complex64],
    rate_hz: float,
    mode: str,
    guard: int,
    *,
    bandwidth_mhz: int = 8,
    offset_hz: float | None = None,
    within_hz: tuple[float, float] | None = None,
) -> Signalling | None:
    """Use the measured mode and guard. A known offset selects one partial multiplex."""
    if mode not in ("2k", "8k") or guard not in (4, 8, 16, 32) or bandwidth_mhz not in (7, 8):
        raise ValueError("unsupported DVB-T parameters")
    repeats = 4 if mode == "8k" else 1
    length = rate_hz * repeats * 1792e-6 / bandwidth_mhz
    n = round(length)
    if n < guard or abs(n - length) > 1e-5 or n % guard:
        return None
    g = n // guard
    step = n + g
    rows = (len(iq) - n) // step
    if rows < 67:
        return None
    # Locate the prefix from its periodic correlation. Transform only a short window.
    x = iq[: step * 320]
    cp = x[n:] * x[:-n].conj()
    rows = len(cp) // step
    folded = cp[: rows * step].reshape(rows, step).mean(axis=0)
    sums = np.cumsum(np.r_[0, folded, folded[:g]])
    start = (int(np.argmax(abs(sums[g:] - sums[:-g]))) + 3 * g // 4) % step
    symbols = np.lib.stride_tricks.sliding_window_view(x[start:], n)[::step]
    spectrum = fft.fft(symbols)
    tones = np.concatenate([_TONES + 1704 * k for k in range(repeats)]) - 852 * repeats
    # TPS tones keep the same phase modulo pi across symbols. Rank possible
    # centres by agreement with that pattern, without consulting a band plan.
    if offset_hz is None:
        d = spectrum[1:] * spectrum[:-1].conj()
        stable = abs((d * d).sum(axis=0)) / (np.sum(abs(d) ** 2, axis=0) + 1e-20)
        score = np.zeros(n + 1704 * repeats)
        # Subtract the noise contribution. Otherwise a full noise grid can
        # outrank a short fragment with fewer visible signalling tones.
        stable = fft.fftshift(stable - np.median(stable))
        if within_hz is not None:
            hz = (np.arange(n) - n // 2) * rate_hz / n
            stable[(hz < within_hz[0]) | (hz > within_hz[1])] = 0
        for tone in tones:
            index = 852 * repeats - tone
            score[index : index + n] += stable
        # Continual pilots have no data modulation. In a weak fragment
        # their correlations survive even when the TPS variance is high.
        pilot = abs(d.sum(axis=0)) / (abs(d).sum(axis=0) + 1e-20)
        pilot = fft.fftshift(pilot - np.median(pilot))
        if within_hz is not None:
            pilot[(hz < within_hz[0]) | (hz > within_hz[1])] = 0
        other = np.zeros_like(score)
        for k in range(repeats):
            for pos in _PILOTS + 1704 * k:
                index = 1704 * repeats - pos
                other[index : index + n] += pilot
        ranked = np.r_[np.argsort(other)[-32:][::-1], np.argsort(score)[-64:][::-1]]
        centres = ranked - n // 2 - 852 * repeats
    else:
        centres = round(offset_hz * n / rate_hz) + np.arange(-8, 9)
    for centre in centres:
        if within_hz is not None:
            # Only use tones belonging to this candidate, even on a crowded slice.
            low, high = within_hz
            if not low - bandwidth_mhz * 5e5 <= centre * rate_hz / n <= high + bandwidth_mhz * 5e5:
                continue
        bins = tones + centre
        if within_hz is not None:
            bins = bins[(bins * rate_hz / n >= within_hz[0]) & (bins * rate_hz / n <= within_hz[1])]
        bins = bins[abs(bins) < n // 2]
        if len(bins) < 5:
            continue
        values = spectrum[:, bins]
        z = (values[1:] * values[:-1].conj()).sum(axis=1)
        phase = np.angle(np.sum(z * z)) / 2
        decisions = (z * np.exp(-1j * phase)).real < 0
        for flip in (False, True):
            bits = "".join(np.where(decisions ^ flip, "1", "0"))
            if result := _blocks(bits, mode, guard):
                return result
    return None
