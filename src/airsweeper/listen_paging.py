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
from airsweeper.listen_bursts import bounds, spans
from airsweeper.listen_fields import page
from airsweeper.listen_readers import ReaderError

NAME = "listen_paging"
VERSION = 2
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
    scale = 22050 // gcd(speed * 8, 22050)
    taps = signal.firwin(20 * scale + 1, 1 / scale, window=("kaiser", 5.0)).astype("f4")
    taps.flags.writeable = False
    return taps


@lru_cache(maxsize=1)
def _syndromes():
    # The extended BCH code has minimum distance six. All radius-two
    # syndromes are distinct, including errors in the parity bit.
    masks = [1 << i for i in range(32)]
    masks += [a | b for a in masks for b in masks if a < b]
    return {mask ^ codeword(mask >> 11): mask for mask in masks}


def _checked(word):
    syndrome = word ^ codeword(word >> 11)
    mask = _syndromes().get(syndrome, 0)
    fixed = word ^ mask
    if fixed in (0, 0xFFFFFFFF) or codeword(fixed >> 11) != fixed:
        return None
    return fixed, mask.bit_count()


def _batches(pcm, speed):
    # Preserve the complete following batch, even for a sync at a DSP join.
    step = CHUNK_SECONDS * AUDIO_RATE
    for start in range(0, len(pcm), step):
        left = max(0, start - AUDIO_RATE)
        block = pcm[left : start + step + 2 * AUDIO_RATE]
        for at, batch in _block(block, speed):
            t = at - 32 + left // AUDIO_RATE * speed
            if start // AUDIO_RATE * speed <= t < (start + step) // AUDIO_RATE * speed:
                yield t + 32, batch


def _block(pcm, speed):
    """Lock to exact sync. Compare sampling phases on this batch alone."""
    samples = signal.resample_poly(
        pcm.astype("f4"), speed * 8, AUDIO_RATE, window=_pager_window(speed)
    )
    bits = (ndimage.uniform_filter1d(samples, 8) < 0).astype("u1")
    sync = np.unpackbits(np.frombuffer((0x7CD215D8).to_bytes(4, "big"), "u1"))
    batches = {}
    for phase in range(8):
        hard = bits[phase::8]
        for inv in (0, 1):
            for match in re.finditer((sync ^ inv).tobytes(), hard.tobytes()):
                i = match.end()
                n = min(16, (len(hard) - i) // 32)
                rows = (hard[i : i + 32 * n] ^ inv).reshape(n, 32)
                words = [_checked(int(w)) for w in np.packbits(rows, axis=1).view(">u4").ravel()]
                exact = sum(w is not None and not w[1] for w in words)
                valid = sum(w is not None for w in words)
                score = exact, valid, -sum(w[1] for w in words if w)
                j = next((k for k in (i - 1, i + 1) if k in batches), i)
                if j not in batches or score > batches[j][0]:
                    batches[j] = score, words
    yield from sorted(batches.items())


_CONTROLS = [
    "NUL",
    "SOH",
    "STX",
    "ETX",
    "EOT",
    "ENQ",
    "ACK",
    "BEL",
    "BS",
    "HT",
    "LF",
    "VT",
    "FF",
    "CR",
    "SO",
    "SI",
    "DLE",
    "DC1",
    "DC2",
    "DC3",
    "DC4",
    "NAK",
    "SYN",
    "ETB",
    "CAN",
    "EM",
    "SUB",
    "ESC",
    "FS",
    "GS",
    "RS",
    "US",
]


def _body(parts, function):
    bits = "".join(f"{part:020b}" for part in parts)
    width = 7 if function else 4
    text = []
    for i in range(0, len(bits) - width + 1, width):
        value = int(bits[i : i + width][::-1], 2)
        if not function:
            text.append("0123456789.U -]["[value])
        elif value < 32:
            text.append(f"<{_CONTROLS[value]}>")
        else:
            text.append("<DEL>" if value == 127 else chr(value))
    return "".join(text)


def _pocsag(pcm, clock_map):
    """Only a checked address and its contiguous checked message words form a page."""
    pages = defaultdict(list)
    counts = defaultdict(lambda: [0, 0])
    for speed in (512, 1200, 2400):
        current = None
        last = None
        body = []
        for at, ((exact, valid, _), words) in _batches(pcm, speed):
            counts[speed][0] += valid if exact >= 3 else 0
            counts[speed][1] += len(words) - (valid if exact >= 3 else 0)
            if last is None or abs(at - last - 544) > 1:
                current = None
            last = at
            if exact < 3:
                current = None
                continue
            for slot, checked in enumerate(words):
                if checked is None:
                    if current is not None:
                        # Keep the checked recipient but withhold all text when
                        # a message or its terminator cannot be established.
                        current.update(certainty="uncertain", text=None, type=None)
                        pages[speed].append(current)
                    current = None
                    continue
                word, errors = checked
                if word >> 31:
                    if current is not None:
                        body.append((word >> 11) & 0xFFFFF)
                        current["corrected_bits"] += errors
                        current["corrected_words"] += int(bool(errors))
                    continue
                # The next checked address or idle terminates the message.
                # Never publish a truncated prefix at EOF or after a bad word.
                if current is not None:
                    current["text"] = _body(body, current["function"])
                    current["type"] = (
                        ("Alpha" if current["function"] else "Numeric") if body else None
                    )
                    pages[speed].append(current)
                current = None
                if word != 0x7A89C197:
                    t = (at + slot * 32) / speed
                    current = {
                        "speed": speed,
                        "address": (word >> 13) * 8 + slot // 2,
                        "function": word >> 11 & 3,
                        "at": float(np.interp(t, *clock_map)) if clock_map else t,
                        "address_corrected": bool(errors),
                        "corrected_words": int(bool(errors)),
                        "corrected_bits": errors,
                    }
                    body = []
    return pages, counts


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
    for item in items:
        if route := re.fullmatch(r"(\d+)\.(\d+)\..+", item.get("routing", "")):
            times = anchors.get((int(route[1]), int(route[2])), [])
            if len(times) == 1:
                item["at"] = float(np.interp(times[0], *clock_map)) if clock_map else times[0]


def _read(pcm, mode, stream=None, clock_map=None):
    if mode == "pocsag":
        return _pocsag(pcm, clock_map)
    pages = defaultdict(list)
    words = defaultdict(lambda: [0, 0])
    anchors = defaultdict(list)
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
    # FLEX_NEXT reports the BCH totals after the messages for each phase.
    # Do not transfer a clean phase's evidence to another phase or frame.
    pending = defaultdict(list)
    for line in result.stdout.decode("latin1").splitlines():
        if m := _STATS.match(line):
            baud, exact, one, two, bad = map(int, m.groups())
            words[baud][0] += exact + one + two
            words[baud][1] += bad
            group = pending.pop((line.split("|")[1], line.split("|")[2]), [])
            if not bad and exact + one + two == 88:
                for item in group:
                    item.update(phase_corrected_words=one + two, phase_corrected_bits=one + 2 * two)
                    pages[baud].append(item)
        elif _FLEX.match(line) and line.startswith("FLEX_NEXT|"):
            item = page(line)
            if "address" in item:
                pending[line.split("|")[2], item["routing"]].append(item)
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


def _combine(choices, mode):
    """Merge independent clocks at address slots or FLEX phases, never by window count."""
    if mode == "flex":
        phases = defaultdict(list)
        for items in choices:
            by_route = defaultdict(list)
            for item in items:
                by_route[item["routing"]].append(item)
            for route, group in by_route.items():
                phases[route].append(group)
        for groups in phases.values():
            # Each candidate is a whole phase with all 88 words checked.
            yield from min(groups, key=lambda g: (g[0]["phase_corrected_bits"], -len(g)))
        return
    slots = []
    for item in sorted((v for values in choices for v in values), key=lambda v: v["at"]):
        # The fastest address slots are 13.3 ms apart.
        if not slots or item["at"] - slots[-1][0]["at"] > 0.005:
            slots.append([])
        slots[-1].append(item)
    for slot in slots:
        if len({(v["address"], v["function"]) for v in slot}) != 1:
            continue
        checked = [v for v in slot if "certainty" not in v]
        best = min(checked or slot, key=lambda v: v["corrected_bits"])
        if len({v["text"] for v in checked}) > 1:
            best = dict(best, certainty="uncertain", text=None, type=None)
        yield best


def read(iq, rate, mode):
    """Locate addresses and frame markers independently of decoder output buffering."""
    if mode not in MODES or rate <= 0:
        raise ValueError("expected paging mode and positive sample rate")
    if len(iq) < rate // 10:
        return [], (0, 0)
    cuts = list(spans(iq, rate, paging=True))
    rows, stats = _read_cuts(iq, rate, mode, cuts)
    if mode == "flex":
        # Restarting multimon-ng can lose sync even with the entire phase
        # inside a cut. Retain phases from the continuous stream too. Do not
        # duplicate a phase, split its pages or count its BCH words twice.
        whole = bounds(iq, rate)
        if cuts != [whole] and whole[1] - whole[0] >= rate:
            stream, totals = _read_cuts(iq, rate, mode, [whole])
            routes = {item["routing"] for _, _, item in rows}
            rows.extend(row for row in stream if row[2]["routing"] not in routes)
            rows.sort(key=lambda row: row[0])
            stats = max(stats, totals, key=lambda pair: pair[0])
    return rows, stats


def _read_cuts(iq, rate, mode, cuts):
    rows = []
    good = bad = 0
    for a, b in cuts:
        if mode == "flex" and b - a < rate:
            # One FLEX phase interleaves 88 words across 1.76 seconds.
            continue
        variants = list(_variants(iq[a:b], rate, mode))
        for speed in sorted(set().union(*(set(x) | set(y) for x, y in variants))):
            valid, invalid = max((stats[speed] for _, stats in variants), key=lambda x: x[0])
            good += valid
            bad += invalid
            choices = [pages[speed] for pages, _ in variants]

            for item in _combine(choices, mode):
                item = item.copy()
                at = item.pop("at", None)
                check = "BCH and parity" if mode == "pocsag" else "multimon-ng BCH"
                if item.get("certainty") == "uncertain":
                    check = None
                if at is None or not 0 <= at < (b - a) / rate:
                    rows.append(
                        (
                            a / rate,
                            check,
                            dict(item, time_window_s=(b - a) / rate, time_basis="range"),
                        )
                    )
                else:
                    basis = "address" if mode == "pocsag" else "frame"
                    rows.append(
                        (
                            a / rate + at,
                            check,
                            dict(
                                item, time_window_s=min(1.0, (b - a) / rate - at), time_basis=basis
                            ),
                        )
                    )
    return rows, (good, bad)
