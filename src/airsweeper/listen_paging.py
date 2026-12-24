"""File-only paging readers. ITU-R M.584 and multimon-ng FLEX_NEXT output.
multimon-ng is an optional external process. Do not log its output.
"""

import re
import subprocess
from collections import defaultdict
from fractions import Fraction
from functools import lru_cache
from math import gcd

import numpy as np
from scipy import ndimage, signal

from airsweeper.listen_fields import page
from airsweeper.listen_readers import ReaderError

NAME = "multimon-ng"
VERSION = 1
MODES = ("pocsag", "flex")

TOLERANCE = 0.011
MAX_RATE = 1 + TOLERANCE


def spectral_peak(samples, frequency, tolerance=TOLERANCE):
    """Return frequency relative to the expected peak, and its coherent fraction."""
    if len(samples) * frequency < 24 or frequency >= 0.5:
        return 1.0, 0.0
    size = 1 << (8 * len(samples) - 1).bit_length()
    centre = size * frequency
    spectrum = abs(np.fft.rfft(samples - samples.mean(), size))
    lo = max(1, round(centre * (1 - tolerance)))
    hi = min(len(spectrum) - 2, round(centre * (1 + tolerance)))
    if hi < lo:
        return 1.0, 0.0
    peak = lo + np.argmax(spectrum[lo : hi + 1])
    left, top, right = spectrum[peak - 1 : peak + 2]
    if top == 0:
        return 1.0, 0.0
    # Interpolate to keep bin rounding from accumulating across long frames.
    shift = 0.5 * (right - left) / (2 * top - left - right) if top > max(left, right) else 0.0
    ratio = np.clip((peak + shift) / centre, 1 - tolerance, 1 + tolerance)
    return float(ratio), float(top / np.abs(samples).sum())


def clock(level, nominal):
    """Both directions of tone change contribute energy at the symbol rate."""
    # Bound the FFT on a long continuous channel. This still covers the
    # complete longest packet (the 5376-symbol test train).
    level = level[: round(nominal * 8192)]
    step = max(1, int(nominal / 8))
    delay = max(1, round(nominal / 2))
    edges = (level[delay::step] - level[:-delay:step]) ** 2
    return spectral_peak(edges, step / nominal)


def windows(iq, fs, min_symbols, nominal):
    """Separate transmitters with different clocks. Keep continuous channels intact."""
    block = max(1, round(fs * 0.0005))
    count = len(iq) // block
    if count < 4:
        return
    power = (abs(iq[: count * block].reshape(count, block)) ** 2).mean(1)
    # A narrow channel has few independent samples per block. Smooth three
    # blocks before estimating the floor so noise spikes cannot join packets.
    power = np.convolve(np.pad(power, 1, mode="edge"), [0.25, 0.5, 0.25], "valid")
    floor = np.percentile(power, 5)
    if not power.max():
        return
    if power.max() < 5 * floor:
        yield 0, len(iq)
        return
    active = np.flatnonzero(power > 4 * floor)
    for span in np.split(active, np.flatnonzero(np.diff(active) > 6) + 1):
        start = max(0, (span[0] - 1) * block)
        stop = min(len(iq), (span[-1] + 2) * block)
        if stop - start >= min_symbols * nominal / MAX_RATE:
            yield int(start), int(stop)


AUDIO_RATE = 22_050
MAX_DEVIATION_HZ = 8_000  # full scale of the audio handed to the tool
CHANNEL_HZ = 9_000  # low-pass either side of the channel centre
CHUNK_SECONDS = 30  # the tool is run on pieces this long, which is as fine as the frame times get


def _resample(x, up_rate, down_rate):
    r = Fraction(up_rate / down_rate).limit_denominator(5000)
    return signal.resample_poly(x, r.numerator, r.denominator)


def _audio(part, chunk, rate):
    """Correct the clock before sending audio to the fixed-rate pager demodulators."""
    pieces = []
    last = 0
    for a, b in windows(chunk, rate, 100, rate / 3200):
        # Choose one clock by transition energy, without trying multiple decodes.
        track = part[a + rate // 500 : min(b - rate // 500, a + rate * 3)]
        best = 0.0
        ratio = 1.0
        for baud in (512, 1200, 1600, 2400, 3200):
            nominal = rate / baud
            smooth = ndimage.uniform_filter1d(track, round(nominal * 0.5))
            candidate, score = clock(smooth, nominal)
            if score > max(best, 0.10):
                ratio, best = candidate, score
        # A continuous page can fill the cut. Its weakest symbols then look
        # like the noise floor. Use the windows only to fit clocks, never to
        # mute what lies between them or before the first or after the last.
        if abs(ratio - 1) >= 0.0001:
            pieces.append(part[last:a])
            pieces.append(np.interp(np.arange(0, b - a, 1 / ratio), np.arange(b - a), part[a:b]))
            last = b
    if pieces:
        part = np.concatenate([*pieces, part[last:]])
    return _resample(part, AUDIO_RATE, rate)


def _segments(iq, fs):
    """Yield the fixed PCM, optionally with the clock-fitted version from the same FM pass."""
    x = np.asarray(iq, np.complex64)
    if len(x) < fs // 20:
        return
    # work at about 50 kS/s with the channel near zero
    rate = 50_000
    if fs != rate:
        x = _resample(x, rate, fs).astype(np.complex64)
    x = signal.oaconvolve(
        x, signal.firwin(201, CHANNEL_HZ, fs=rate).astype(np.float32), mode="same"
    )
    step = rate // 100
    fm = np.angle(x[1:] * np.conj(x[:-1])).astype(np.float32) * (rate / (2 * np.pi))
    size = CHUNK_SECONDS * rate
    for start in range(0, len(fm), size):
        part = fm[start : start + size]
        if len(part) < rate // 10:
            continue
        chunk = x[start : start + len(part)]
        power = (np.abs(chunk[: len(chunk) // step * step]) ** 2).reshape(-1, step).mean(1)
        if power.max() == 0:
            continue
        loud = power >= np.percentile(
            power, 90
        )  # offset comes from the strongest tenth, where any signal is
        live = part[: len(power) * step][loud.repeat(step)]
        offset = float(np.mean(np.percentile(live, [15, 85])))  # midway between the two tones
        offset = float(np.clip(offset, -MAX_DEVIATION_HZ / 2, MAX_DEVIATION_HZ / 2))
        centered = part - offset
        audio = _resample(centered, AUDIO_RATE, rate)
        pcm = np.clip(audio / MAX_DEVIATION_HZ * 24_000, -32_000, 32_000).astype("<i2")
        fixed = (start / rate, offset, len(part) / rate, pcm)
        clocked = _audio(centered, chunk, rate)
        fitted = np.clip(clocked / MAX_DEVIATION_HZ * 24_000, -32_000, 32_000).astype("<i2")
        yield (*fixed[:3], fitted), fixed


def codeword(data21):
    """A 32-bit codeword from its 21 information bits."""
    rem = data21 << 10
    for bit in range(30, 9, -1):
        if rem >> bit & 1:
            rem ^= 0x769 << (bit - 10)
    word = (data21 << 10 | rem) << 1
    return word | word.bit_count() & 1


@lru_cache(maxsize=3)
def _pager_window(speed):
    # Match scipy.signal.resample_poly's default Kaiser design and input dtype.
    # The 512 baud window alone has 220501 taps. Only three ratios are used.
    scale = 22050 // gcd(speed * 4, 22050)
    taps = signal.firwin(20 * scale + 1, 1 / scale, window=("kaiser", 5.0)).astype("f4")
    taps.flags.writeable = False
    return taps


def pager_words(pcm, emit):
    """Require an exact sync and select the phase with most exact BCH + parity words per batch."""
    source = pcm.astype("f4")
    for speed in (512, 1200, 2400):
        samples = signal.resample_poly(source, speed * 4, 22050, window=_pager_window(speed))
        bits = (ndimage.uniform_filter1d(samples, 4) < 0).astype("u1")
        sync = np.unpackbits(np.frombuffer((0x7CD215D8).to_bytes(4, "big"), "u1"))
        batches = {}
        for phase in range(4):
            hard = bits[phase::4]
            for inv in (0, 1):
                for match in re.finditer((sync ^ inv).tobytes(), hard.tobytes()):
                    i = match.end()
                    n = min(16, (len(hard) - i) // 32)
                    rows = (hard[i : i + 32 * n] ^ inv).reshape(n, 32)
                    words = np.packbits(rows, axis=1).view(">u4").ravel()
                    good = sum(
                        w not in (0, 0xFFFFFFFF) and codeword(w >> 11) == w for w in map(int, words)
                    )
                    j = next((k for k in batches if abs(k - i) <= 1), i)
                    batches[j] = max(batches.get(j, (0, 0)), (good, n - good))
        for good, bad in batches.values():
            emit(0, None, "words", valid=good, invalid=bad, speed=speed)


_FLEX = re.compile(
    r"^FLEX(?:_NEXT)?[|:].*?\b(1600|3200|6400)/(\d)\b.*?[| ](ALN|NUM|TON|BIN|HEX|SPN|INS|SIN|NNM|UNK)[| ]"
)
_STATS = re.compile(r"^FLEX_NEXT\|(\d+)/\d+\|[^|]+\|BCH\|[^|]+\|0:(\d+)\|1:(\d+)\|2:(\d+)\|U:(\d+)")


def _read(pcm, mode):
    pages = defaultdict(list)
    words = defaultdict(lambda: [0, 0])

    def count(t, offset, event, *, speed, valid, invalid):
        words[speed][0] += valid
        words[speed][1] += invalid

    if mode == "pocsag":
        pager_words(pcm, count)
    pad = np.zeros(11025, "<i2")
    try:
        result = subprocess.run(
            [
                "multimon-ng",
                "-v",
                "1",
                "-q",
                "-c",
                "-t",
                "raw",
                "-a",
                "POCSAG512",
                "-a",
                "POCSAG1200",
                "-a",
                "POCSAG2400",
                "-a",
                "FLEX_NEXT",
                "-",
            ],
            input=np.r_[pad, pcm, pad].astype("<i2").tobytes(),
            capture_output=True,
            check=True,
            timeout=45,
        )
    except OSError, subprocess.SubprocessError:
        raise ReaderError("multimon-ng failed to read the channel") from None
    for line in result.stdout.decode("latin1").splitlines():
        if mode == "pocsag":
            if m := re.match(r"^POCSAG(512|1200|2400): Address:", line):
                pages[int(m[1])].append(page(line))
        elif m := _STATS.match(line):
            baud, exact, one, two, bad = map(int, m.groups())
            count(0, 0, "words", speed=baud, valid=exact + one + two, invalid=bad)
        elif m := _FLEX.match(line):
            pages[int(m[1])].append(page(line))
    return pages, words


def read(iq, rate, mode):
    """Return private window-relative pages and independent good/bad word counts."""
    rows = []
    good = bad = 0
    if mode not in MODES or rate <= 0:
        raise ValueError("expected paging mode and positive sample rate")
    for fitted, fixed in _segments(iq, rate):
        variants = [_read(fitted[3], mode)]
        if not np.array_equal(fitted[3], fixed[3]):
            variants.append(_read(fixed[3], mode))
        for speed in sorted(set().union(*(set(a) | set(b) for a, b in variants))):
            valid, invalid = max((b[speed] for _, b in variants), key=lambda x: x[0])
            good += valid
            bad += invalid
            # Never validate a page with the other clock's word count.
            eligible = [a[speed] for a, counts in variants if counts[speed][0] >= 3]
            for item in max(eligible, key=len, default=[]):
                rows.append((fixed[0], "multimon-ng BCH", dict(item, time_window_s=fixed[2])))
    return rows, (good, bad)
