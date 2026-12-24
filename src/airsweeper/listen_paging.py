"""File-only paging readers. ITU-R M.584 and multimon-ng FLEX_NEXT output.
multimon-ng is an optional external process. Do not log its output.
"""

import re
import subprocess
import tempfile
from collections import defaultdict
from fractions import Fraction
from functools import lru_cache
from math import gcd

import numpy as np
from scipy import ndimage, signal

from airsweeper.diagnostics import run_program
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
CHUNK_SECONDS = 30  # DSP workspace only. Never restart the decoder at this interval.


def _resample(x, up_rate, down_rate):
    r = Fraction(up_rate / down_rate).limit_denominator(5000)
    return signal.resample_poly(x, r.numerator, r.denominator)


def _audio(part, chunk, rate, clock_map):
    """Correct the clock before sending audio to the fixed-rate pager demodulators."""
    pieces = []
    fitted, real = clock_map
    origin, source = fitted[-1], real[-1]
    shift = 0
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
            fitted.append(origin + (a + shift) / rate)
            real.append(source + a / rate)
            shift += len(pieces[-1]) - (b - a)
            fitted.append(origin + (b + shift) / rate)
            real.append(source + b / rate)
            last = b
    if pieces:
        part = np.concatenate([*pieces, part[last:]])
    return _resample(part, AUDIO_RATE, rate)


def _segments(iq, fs, clock_map):
    """Filter with a guard on either side. Retain silence and the phase step across joins."""
    rate = 50_000
    taps = signal.firwin(201, CHANNEL_HZ, fs=rate).astype(np.float32)
    step = rate // 100
    guard = fs // 10
    size = fs * CHUNK_SECONDS
    for pos in range(0, len(iq), size):
        first = max(0, pos - guard)
        x = np.asarray(iq[first : pos + size + guard], np.complex64)
        if fs != rate:
            x = _resample(x, rate, fs).astype(np.complex64)
        x = signal.oaconvolve(x, taps, mode="same")
        left = round((pos - first) * rate / fs)
        x = x[left : left + CHUNK_SECONDS * rate + 1]
        part = np.angle(x[1:] * np.conj(x[:-1])).astype(np.float32) * (rate / (2 * np.pi))
        if not len(part):
            continue
        chunk = x[:-1]
        power = (np.abs(chunk[: len(chunk) // step * step]) ** 2).reshape(-1, step).mean(1)
        fitted_time, real_time = clock_map
        origin = fitted_time[-1]
        if not power.size or not power.max():
            silence = np.zeros(round(len(part) * AUDIO_RATE / rate), "<i2")
            fitted_time.append(origin + len(silence) / AUDIO_RATE)
            real_time.append(pos / fs + len(part) / rate)
            yield silence, silence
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
        clocked = _audio(centered, chunk, rate, clock_map)
        fitted_time.append(origin + len(clocked) / AUDIO_RATE)
        real_time.append(pos / fs + len(part) / rate)
        fitted = np.clip(clocked / MAX_DEVIATION_HZ * 24_000, -32_000, 32_000).astype("<i2")
        yield fitted, pcm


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


def pager_words(pcm, emit, limit=None, anchors=None, base=0):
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
                    if j not in batches or good > batches[j][0]:
                        batches[j] = good, n - good, words
        for at, (good, bad, words) in batches.items():
            if limit is not None and at - 32 >= limit * speed:
                continue
            emit(0, None, "words", valid=good, invalid=bad, speed=speed)
            if anchors is not None:
                for slot, w in enumerate(map(int, words)):
                    if w >> 31 or w in (0, 0x7A89C197) or codeword(w >> 11) != w:
                        continue
                    address = (w >> 13) * 8 + slot // 2
                    anchors[speed, address, w >> 11 & 3].append(base + (at + slot * 32) / speed)


_FLEX = re.compile(
    r"^FLEX(?:_NEXT)?[|:].*?\b(1600|3200|6400)/(\d)\b.*?[| ](ALN|NUM|TON|BIN|HEX|SPN|INS|SIN|NNM|UNK)[| ]"
)
_STATS = re.compile(r"^FLEX_NEXT\|(\d+)/\d+\|[^|]+\|BCH\|[^|]+\|0:(\d+)\|1:(\d+)\|2:(\d+)\|U:(\d+)")


def _flex_times(pcm, limit):
    """FLEX sync A and exact BCH frame information. Match by cycle and frame."""
    samples = signal.resample_poly(pcm.astype("f4"), 6400, AUDIO_RATE)
    bits = (ndimage.uniform_filter1d(samples, 4) > 0).astype("u1")
    marker = np.unpackbits(np.frombuffer(bytes.fromhex("59395555"), "u1"))
    seen = set()
    for phase in range(4):
        hard = bits[phase::4]
        for inv in (0, 1):
            for match in re.finditer((marker ^ inv).tobytes(), hard.tobytes()):
                # After A come inverse mode (16), reversals (16), then FIW.
                at = match.start()
                start = match.end() + 32
                if at >= limit * 1600 or start + 32 > len(hard):
                    continue
                word = int.from_bytes(np.packbits(hard[start : start + 32] ^ inv).tobytes())
                if codeword(word >> 11) != word:
                    continue
                value = int(f"{word >> 11:021b}"[::-1], 2)
                if sum(value >> k & 15 for k in range(0, 21, 4)) % 16 != 15:
                    continue
                key = (value >> 4 & 15, value >> 8 & 127)
                if not any((key, at + d) in seen for d in (-1, 0, 1)):
                    seen.add((key, at))
                    yield key, at / 1600


def _place(items, anchors, clock_map):
    """Use only unambiguous matches. A FLEX phase can carry multiple pages."""
    groups = defaultdict(list)
    for item in items:
        if "function" in item:
            key = (item["speed"], item["address"], item["function"])
        elif route := re.fullmatch(r"(\d+)\.(\d+)\..+", item.get("routing", "")):
            key = (int(route[1]), int(route[2]))
        else:
            continue
        groups[key].append(item)
    for key, group in groups.items():
        times = sorted(anchors.get(key, []))
        if len(key) == 2:
            # A single frame can contain all the pages. Identical counts
            # cannot disambiguate a cycle/frame number after it wraps.
            if len(times) != 1:
                continue
            times *= len(group)
        if len(times) != len(group):
            continue
        for item, t in zip(group, times, strict=True):
            item["at"] = float(np.interp(t, *clock_map)) if clock_map else t


def _read(pcm, mode, stream=None, clock_map=None):
    pages = defaultdict(list)
    words = defaultdict(lambda: [0, 0])

    def count(t, offset, event, *, speed, valid, invalid):
        words[speed][0] += valid
        words[speed][1] += invalid

    anchors = defaultdict(list)
    if mode == "pocsag":
        # Look ahead through a complete 512 baud batch, counting syncs only in the core.
        step = CHUNK_SECONDS * AUDIO_RATE
        for start in range(0, len(pcm), step):
            pager_words(
                pcm[start : start + step + 2 * AUDIO_RATE],
                count,
                CHUNK_SECONDS,
                anchors,
                start / AUDIO_RATE,
            )
    else:
        step = CHUNK_SECONDS * AUDIO_RATE
        for start in range(0, len(pcm), step):
            left = max(0, start - AUDIO_RATE // 10)
            for key, t in _flex_times(
                pcm[left : start + step + AUDIO_RATE], (start + step - left) / AUDIO_RATE
            ):
                if t * AUDIO_RATE >= start - left:
                    anchors[key].append(t + left / AUDIO_RATE)
    if stream is not None:
        stream.seek(0)
        source = {"stdin": stream}
    else:
        pad = np.zeros(11025, "<i2")
        source = {"input": np.r_[pad, pcm, pad].astype("<i2").tobytes()}
    try:
        result = run_program(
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
            **source,
            capture_output=True,
            check=True,
            timeout=45 + len(pcm) // AUDIO_RATE,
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
    for items in pages.values():
        _place(items, anchors, clock_map)
    return pages, words


def _variants(iq, rate, mode):
    clock_map = ([0.0], [0.0])
    if len(iq) <= rate * CHUNK_SECONDS:
        for fitted, fixed in _segments(iq, rate, clock_map):
            yield _read(fitted, mode, clock_map=clock_map)
            if not np.array_equal(fitted, fixed):
                yield _read(fixed, mode)
        return
    # One uninterrupted decoder per clock. Anonymous files bound resident PCM
    # memory and disappear on close, including on a timeout or failed reader.
    with tempfile.TemporaryFile() as fitted_file, tempfile.TemporaryFile() as fixed_file:
        streams = (fitted_file, fixed_file)
        pad = bytes(AUDIO_RATE)
        for stream in streams:
            stream.write(pad)
        distinct = False
        for fitted, fixed in _segments(iq, rate, clock_map):
            distinct |= not np.array_equal(fitted, fixed)
            fitted_file.write(fitted)
            fixed_file.write(fixed)
        for stream in streams[: 2 if distinct else 1]:
            count = (stream.tell() - len(pad)) // 2
            if count:
                stream.write(pad)
                stream.flush()
                pcm = np.memmap(stream, dtype="<i2", mode="r", offset=len(pad), shape=(count,))
                yield _read(pcm, mode, stream, clock_map if stream is fitted_file else None)


def read(iq, rate, mode):
    """Locate addresses and frame markers independently of decoder output buffering."""
    if mode not in MODES or rate <= 0:
        raise ValueError("expected paging mode and positive sample rate")
    rows = []
    good = bad = 0
    if len(iq) < rate // 10:
        return rows, (good, bad)
    variants = list(_variants(iq, rate, mode))
    for speed in sorted(set().union(*(set(a) | set(b) for a, b in variants))):
        valid, invalid = max((b[speed] for _, b in variants), key=lambda x: x[0])
        good += valid
        bad += invalid
        # Never validate a page with the other clock's word count.
        eligible = [a[speed] for a, counts in variants if counts[speed][0] >= 3]
        for item in max(eligible, key=len, default=[]):
            at = item.pop("at", None)
            if at is None or not 0 <= at < len(iq) / rate:
                rows.append(
                    (
                        0.0,
                        "multimon-ng BCH",
                        dict(item, time_window_s=len(iq) / rate, time_basis="range"),
                    )
                )
            else:
                basis = "address" if mode == "pocsag" else "frame"
                rows.append(
                    (
                        at,
                        "multimon-ng BCH",
                        dict(item, time_window_s=min(1.0, len(iq) / rate - at), time_basis=basis),
                    )
                )
    return rows, (good, bad)
