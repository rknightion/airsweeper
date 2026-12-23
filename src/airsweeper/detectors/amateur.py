"""CW, RTTY, PSK31, FT8 and SSTV, received directly or, for SSTV, as the sound of an FM channel.

Sources: ITU-R M.1677 (Morse code and its 1:3:7 timing), ITU-T S.1 (ITA2 start-stop characters), the
ARRL publication of the PSK31 specification (31.25 baud, varicode), "The FT4 and FT8 Communication
Protocols" (QEX 2020: 6.25 baud, 8 tones, Costas arrays at symbols 0, 36 and 72) and the SSTV
Handbook (line times, 1,200 Hz sync, VIS header).

These signals are far narrower than the channel they arrive in, so each detector first cuts out its
own narrow band. None of the modes is checked by its code here, so nothing is reported above
"measured".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact, score_count, score_db


@dataclass(frozen=True, slots=True)
class _Spectrum:
    """The transform of a stretch of samples, from which narrow bands are cut."""

    bins: NDArray[np.complex64]
    step: float  # Hz between bins
    seconds: float

    def index(self, hz: NDArray | float) -> NDArray:
        return np.rint(np.asarray(hz) / self.step).astype(np.int64) % self.bins.size

    def cut(self, centre_hz: float, width_hz: float, rate_hz: float) -> NDArray[np.complex64]:
        """The band around centre_hz, moved to 0, at rate_hz (which must be a whole number of bins)."""
        points = round(rate_hz * self.seconds)
        offsets = fft.fftfreq(points, 1 / points)
        ramp = np.clip((0.65 * width_hz - np.abs(offsets) * self.step) / (0.3 * width_hz), 0, 1)
        middle = round(centre_hz / self.step)
        part = self.bins[(offsets.astype(np.int64) + middle) % self.bins.size]
        return fft.ifft(part * ramp.astype(np.float32)) * np.float32(points / self.bins.size)

    def smooth(self, width_hz: float, reach_hz: float) -> tuple[NDArray[np.float64], NDArray]:
        """Frequencies within reach_hz of the middle, and the power in width_hz around each."""
        half = min(round(reach_hz / self.step), self.bins.size // 2 - 1)
        power = np.abs(np.concatenate([self.bins[-half:], self.bins[: half + 1]])) ** 2
        size = max(1, round(width_hz / self.step))
        return self.step * np.arange(-half, half + 1.0), ndimage.uniform_filter1d(power, size)


def _transform(
    values: NDArray, rate_hz: float, seconds: float, pieces: list[slice] | None = None
) -> _Spectrum:
    """Of the longest stretch that is continuous in time, in whole tenths of a second."""
    if pieces:
        values = values[max(pieces, key=lambda s: s.stop - s.start)]
    tenths = min(int(values.size / rate_hz * 10), round(seconds * 10))
    size = round(tenths * rate_hz / 10)
    return _Spectrum(fft.fft(values[:size]), 10 / max(1, tenths), tenths / 10)


def _reach(candidate: Candidate) -> float:
    return 0.5 * candidate.width_hz + 600.0


def _runs(mask: NDArray[np.bool_]) -> tuple[NDArray[np.int64], NDArray[np.bool_]]:
    """Lengths of the runs of equal values, and the value of each."""
    edges = np.flatnonzero(np.diff(mask.view(np.int8))) + 1
    starts = np.concatenate([[0], edges])
    return np.diff(np.append(starts, mask.size)), mask[starts]


def _extent(candidate: Candidate) -> float:
    """From first to last time on air. A weak narrow signal shows as scattered moments, however
    steady it is.
    """
    return candidate.spans[-1].stop - candidate.spans[0].start if candidate.spans else 0.0


def _is_narrow(candidate: Candidate) -> bool:
    # one line fills about four bins of the survey, which is 5 kHz
    return candidate.width_hz <= 7_000


MORSE = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E", "..-.": "F", "--.": "G",
    "....": "H", "..": "I", ".---": "J", "-.-": "K", ".-..": "L", "--": "M", "-.": "N",
    "---": "O", ".--.": "P", "--.-": "Q", ".-.": "R", "...": "S", "-": "T", "..-": "U",
    "...-": "V", ".--": "W", "-..-": "X", "-.--": "Y", "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4", ".....": "5",
    "-....": "6", "--...": "7", "---..": "8", "----.": "9",
    ".-.-.-": ".", "--..--": ",", "..--..": "?", "-..-.": "/", "-...-": "=", ".-.-.": "+",
    "...-.-": "<SK>", ".-...": "<AS>", "-....-": "-", "-.--.": "(", "-.--.-": ")", "---...": ":",
}  # fmt: skip


class Cw:
    """A carrier keyed with dots and dashes: marks of 1 and 3 units, gaps of 1, 3 and 7."""

    name = "cw"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("cw",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"speed": Fact("words a minute", 4, 65)}

    MARKS = 18

    def wants(self, candidate: Candidate) -> bool:
        # the clicks of a strong one spread wider than its line
        return candidate.width_hz <= 12_000 and _extent(candidate) >= 2.0

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        spectrum = _transform(subject.iq, subject.rate_hz, 20.0, subject.pieces)
        if spectrum.seconds < 2.0:
            return
        freqs, power = spectrum.smooth(4.0, _reach(subject.candidate))
        rate = 1000.0
        level = np.abs(spectrum.cut(float(freqs[np.argmax(power)]), 100.0, rate))
        low, high = np.percentile(level, [15, 85])
        if high < 2.5 * low:  # on all the time
            return
        marks, gaps = self._timing(level, 0.5 * (low + high), 0.12 * (high - low))
        if marks.size < self.MARKS:
            return
        unit = self._unit(marks / rate, gaps / rate)
        if unit is None:
            return
        text, letters, known = self._read(marks / rate / unit, gaps / rate / unit)
        if letters < 4 or known < 0.85 * letters:
            return
        yield Evidence(
            "cw",
            Certainty.MEASURED,
            score_count(marks.size, self.MARKS),
            {"speed": round(1.2 / unit, 1), "carries": "data"},
            content=(text,),
        )

    @staticmethod
    def _timing(
        level: NDArray[np.floating], middle: float, margin: float
    ) -> tuple[NDArray[np.int64], NDArray[np.int64]]:
        """Lengths of the marks and the gaps between them, without the cut-off ones at the ends."""
        state = np.zeros(level.size, np.int8)
        state[level > middle + margin] = 1
        state[level < middle - margin] = -1
        # between the two thresholds the last clear state holds
        last = np.maximum.accumulate(np.where(state != 0, np.arange(level.size), 0))
        lengths, values = _runs(state[last] > 0)
        lengths, values = lengths[1:-1], values[1:-1]
        if values.size and not values[0]:
            lengths, values = lengths[1:], values[1:]
        if values.size and not values[-1]:
            lengths, values = lengths[:-1], values[:-1]
        return lengths[values], lengths[~values]

    @staticmethod
    def _unit(marks: NDArray[np.floating], gaps: NDArray[np.floating]) -> float | None:
        """The length of a dot, if marks and gaps keep to the ratios of Morse."""
        best: tuple[float, float] | None = None
        for unit in np.geomspace(0.02, 0.26, 80):
            m, g = marks / unit, gaps / unit
            # a mark of two units must fit neither, or any keyed data would pass
            dots, dashes = np.abs(m - 1) < 0.4, np.abs(m - 3.1) < 0.7
            short, middle, long = np.abs(g - 1) < 0.45, np.abs(g - 3) < 0.9, g > 4.5
            if np.mean(dots | dashes) < 0.94 or np.mean(short | middle | long) < 0.88:
                continue
            if dots.sum() < 3 or dashes.sum() < 3 or short.sum() < 5 or middle.sum() < 2:
                continue
            ratio = float(m[dashes].mean() / m[dots].mean())
            # each kind of mark has one length; a hand varies it by a tenth or two
            loose = max(float(m[kind].std() / m[kind].mean()) for kind in (dots, dashes))
            if not 2.5 <= ratio <= 4.0 or loose > 0.17:
                continue
            error = float(np.abs(m[dots] - 1).mean() + np.abs(m[dashes] / 3 - 1).mean())
            if best is None or error < best[0]:
                best = (error, float(unit))
        return best[1] if best else None

    @staticmethod
    def _read(marks: NDArray[np.floating], gaps: NDArray[np.floating]) -> tuple[str, int, int]:
        text, letter, letters, known = "", "", 0, 0
        for mark, gap in zip(marks, np.append(gaps, 9.0), strict=True):
            letter += "." if mark < 2 else "-"
            if gap < 2:
                continue
            found = MORSE.get(letter)
            letters += 1
            known += found is not None
            text += (found or "?") + (" " if gap > 5 else "")
            letter = ""
        return text.strip(), letters, known


LETTERS = "\0E\nA SIU\rDRJNFCKTZLWHYPQOBG\x0eMXV\x0f"
FIGURES = "\x003\n- '87\r\x054\x07,!:(5+)2\x066019?&\x0e./=\x0f"


class Rtty:
    """Two tones that spell start-stop characters: a space, five bits, and a mark of 1.5 bits."""

    name = "rtty"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("rtty",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"rate": Fact("baud", 40, 60), "shift": Fact("Hz", 100, 1000)}

    SHIFTS = (170.0, 425.0, 450.0, 850.0)
    BAUDS = (1000 / 22, 50.0)
    LETTERS_NEEDED = 12

    def wants(self, candidate: Candidate) -> bool:
        return _is_narrow(candidate) and _extent(candidate) >= 1.5

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        spectrum = _transform(subject.iq, subject.rate_hz, 12.0, subject.pieces)
        if spectrum.seconds < 1.5:
            return
        freqs, power = spectrum.smooth(50.0, _reach(subject.candidate) + 450)
        best = (0.0, 0.0, 0.0)
        for shift in self.SHIFTS:
            half = round(shift / 2 / spectrum.step)
            pair = np.minimum(power[: -2 * half], power[2 * half :])
            top = int(np.argmax(pair))
            if pair[top] > best[0]:
                best = (float(pair[top]), float(freqs[top + half]), shift)
        _, centre, shift = best
        if best[0] < 4 * float(np.median(power)):
            return
        rate = 1000.0
        upper = np.abs(spectrum.cut(centre + shift / 2, 75.0, rate)) ** 2
        lower = np.abs(spectrum.cut(centre - shift / 2, 75.0, rate)) ** 2
        balance = (upper - lower) / (upper + lower + 1e-20)
        if np.mean(np.abs(balance) > 0.5) < 0.75:  # both tones at once, or neither
            return
        found = max(
            ((*self._frames(level > 0, rate / baud), baud)
             for level in (balance, -balance) for baud in self.BAUDS),
            key=lambda f: (len(f[0]) * f[1], f[2]),
        )  # fmt: skip
        codes, framed, aligned, baud = found
        if len(codes) < self.LETTERS_NEEDED or framed < 0.9 or aligned < 0.85:
            return
        if len(set(codes)) < 3:
            return
        yield Evidence(
            "rtty",
            Certainty.MEASURED,
            score_count(len(codes), self.LETTERS_NEEDED),
            {"rate": round(baud, 2), "shift": shift, "carries": "data"},
            content=(self._text(codes),),
        )

    @staticmethod
    def _frames(mark: NDArray[np.bool_], bit: float) -> tuple[list[int], float, float]:
        """Characters, the share with a good stop bit, and the share of changes that fall between
        bits.
        """
        falls = np.flatnonzero(mark[:-1] & ~mark[1:]) + 1
        changes = np.flatnonzero(mark[:-1] != mark[1:]) + 1
        codes: list[int] = []
        bad = 0
        on_time: list[NDArray[np.bool_]] = []
        at = 0
        while True:
            k = int(np.searchsorted(falls, at))
            if k >= falls.size or falls[k] + 7 * bit >= mark.size:
                break
            start = int(falls[k])
            places = np.rint(start + (np.arange(7) + 0.5) * bit).astype(int)
            values = mark[places]
            if values[0] or not values[6]:
                bad += 1
                at = start + 1
                continue
            codes.append(int(np.dot(values[1:6], 1 << np.arange(5))))
            inside = changes[(changes > start) & (changes < start + 6.5 * bit)]
            away = (inside - start) / bit
            on_time.append(np.abs(away - np.rint(away)) < 0.22)
            at = round(start + 6.6 * bit)
        aligned = float(np.mean(np.concatenate(on_time))) if on_time else 0.0
        return codes, len(codes) / max(1, len(codes) + bad), aligned

    @staticmethod
    def _text(codes: list[int]) -> str:
        table, out = LETTERS, ""
        for code in codes:
            if code == 27:
                table = FIGURES
            elif code == 31:
                table = LETTERS
            else:
                out += table[code]
        return "".join(max(c, " ") for c in out).strip()


VARICODE = {
    " ": "1", "e": "11", "t": "101", "a": "1011", "o": "111", "i": "1101", "n": "1111",
    "s": "10111", "r": "10101", "l": "11011", "h": "101011", "d": "101101", "c": "101111",
    "u": "110111", "p": "1111111", "m": "111011", "f": "111101", "g": "1011011", "y": "1011101",
    "b": "1011111", "w": "1101011", "v": "1111011", "k": "10111111", ",": "1110101",
    ".": "1010111", "0": "10110111", "1": "10111101", "2": "11101101", "3": "11111111",
    "4": "101110111", "5": "101011011", "6": "101101011", "7": "110101101", "8": "110101011",
    "9": "110110111", "-": "110101", "A": "1111101", "C": "10101101", "D": "10110101",
    "E": "1110111", "F": "11011011", "G": "11111101", "H": "101010101", "I": "1111111",
    "K": "101111101", "L": "11010111", "M": "10111011", "N": "11011101", "O": "10101011",
    "P": "11010101", "Q": "111011101", "R": "10101111", "S": "1101111", "T": "1101101",
    "U": "101010111", "V": "110110101", "W": "101011101", "X": "101110101", "Y": "101111011",
    "Z": "1010101101", "B": "11101011", "?": "1010101111", "/": "110101111", "=": "1010101",
}  # fmt: skip


class Psk31:
    """Phase reversals at 31.25 baud, with the envelope dipping to nothing at each."""

    name = "psk31"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("psk31",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"rate": Fact("baud", 31, 32)}

    BAUD = 31.25
    SPS = 16
    LINE_DB = 10.0
    SYMBOLS = 60

    def wants(self, candidate: Candidate) -> bool:
        return _is_narrow(candidate) and _extent(candidate) >= 1.5

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        spectrum = _transform(subject.iq, subject.rate_hz, 12.0, subject.pieces)
        if spectrum.seconds < 2.0:
            return
        freqs, power = spectrum.smooth(60.0, _reach(subject.candidate))
        centre = float(freqs[np.argmax(power)])
        rate = self.BAUD * self.SPS
        base = spectrum.cut(centre, 100.0, rate)
        size = base.size
        step = rate / (4 * size)
        squared = np.abs(fft.fft(base**2, 4 * size))
        apart = round(self.BAUD / step)
        near = np.arange(-round(70 / step), round(70 / step) + 1)
        comb = squared[near] + 0.5 * (squared[near - apart] + squared[near + apart])
        offset = float(near[np.argmax(comb)]) * step / 2
        n = np.arange(size)
        base = base * np.exp(-2j * np.pi * offset / rate * n)
        clock = np.abs(base) ** 2
        lines = np.abs(fft.rfft((clock - clock.mean()) * np.hanning(size)))
        at = round(self.BAUD * size / rate)
        height = float(lines[at - 1 : at + 2].max())
        around = lines[max(1, at - round(12 * size / rate)) : at + round(12 * size / rate)]
        margin = 20 * float(np.log10(height / (np.median(around) + 1e-20)))
        if margin < self.LINE_DB:
            return
        phase = float(np.angle(np.sum(clock * np.exp(-2j * np.pi * n / self.SPS))))
        first = (-phase / (2 * np.pi) * self.SPS) % self.SPS
        centres = np.arange(first, size - self.SPS, self.SPS)
        symbols = base[np.rint(centres).astype(int)]
        between = np.abs(base[np.rint(centres + self.SPS / 2).astype(int)])[:-1]
        change = symbols[1:] * np.conj(symbols[:-1])
        if change.size < self.SYMBOLS:
            return
        purity = float(np.abs(change.real).sum() / np.abs(change).sum())
        flips = change.real < 0
        share = float(flips.mean())
        if purity < 0.88 or share < 0.12:
            return
        low, high = np.percentile(np.abs(symbols), [20, 80])
        if low < 0.4 * high:  # a symbol is always sent at full level: gaps mean a keyed carrier
            return
        full = float(np.median(np.abs(symbols)))
        if np.median(between[flips]) > 0.45 * full:
            return
        if share < 0.95 and np.median(between[~flips]) < 0.6 * full:
            return
        text = self._text(flips)
        if text is None:
            return
        yield Evidence(
            "psk31",
            Certainty.MEASURED,
            score_db(margin - self.LINE_DB),
            {"rate": self.BAUD, "carries": "data" if text else "idle"},
            content=(text,) if text else (),
        )

    @staticmethod
    def _text(flips: NDArray[np.bool_]) -> str | None:
        """Letters are 1 to 10 bits long and two or more reversals part them; None if that does not
        hold.
        """
        parts = "".join("0" if f else "1" for f in flips).split("00")
        letters = [part.strip("0") for part in parts if part.strip("0")]
        if not letters:
            return ""
        if np.mean([len(part) <= 10 for part in letters]) < 0.85:
            return None
        table = {code: letter for letter, code in VARICODE.items()}
        return "".join(table.get(part, "?") for part in letters).strip()


COSTAS = (3, 1, 4, 0, 6, 5, 2)


class Ft8:
    """Costas arrays of 7 tones, 36 symbols of 0.16 s apart. Finds any number of signals in the
    channel.
    """

    name = "ft8"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("ft8",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"signals": Fact("signals", 1, 100)}

    HITS = 13  # of the 14 tones of two arrays; noise does this in 7 channels of a million
    CONTRAST_DB = 6.0

    def wants(self, candidate: Candidate) -> bool:
        return candidate.width_hz <= 6_500 and _extent(candidate) >= 4.0

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        spectrum = _transform(subject.iq, subject.rate_hz, 20.0, subject.pieces)
        if spectrum.seconds < 7.0:
            return
        reach = _reach(subject.candidate)
        rate = 3_200.0 if reach < 1_300 else 6_400.0
        base = spectrum.cut(0.0, min(2 * reach, 0.77 * rate), rate)
        symbol = round(0.16 * rate)
        hop = symbol // 4
        frames = np.lib.stride_tricks.sliding_window_view(base, symbol)[::hop]
        window = np.hanning(symbol + 1)[:-1].astype(np.float32) ** 0.5
        power = np.abs(fft.fft(frames * window, 2 * symbol, axis=1)) ** 2
        power = fft.fftshift(power, axes=1).astype(np.float32)
        # frames are a quarter of a symbol apart, bins half a tone apart
        tones = np.stack([power[:, 2 * i : power.shape[1] - 14 + 2 * i] for i in range(8)])
        loudest = tones.max(axis=0)
        others = (tones.sum(axis=0) - loudest) / 7
        rows = power.shape[0] - 4 * 6
        hits = np.zeros((rows, loudest.shape[1]), np.int16)
        contrast = np.zeros((rows, loudest.shape[1]), np.float32)
        for k, tone in enumerate(COSTAS):
            here = slice(4 * k, 4 * k + rows)
            right = tones[tone, here] >= loudest[here]
            hits += right
            contrast += np.where(right, np.log10(loudest[here] / (others[here] + 1e-20)), 0)
        apart = 4 * 36
        if rows <= apart:
            return
        both = hits[:-apart] + hits[apart:]
        depth = 10 * (contrast[:-apart] + contrast[apart:]) / 14
        good = (both >= self.HITS) & (depth >= self.CONTRAST_DB)
        if not good.any():
            return
        columns = np.flatnonzero(good.any(axis=0))
        signals = 1 + int(np.count_nonzero(np.diff(columns) > 8))  # one signal is 8 tones wide
        yield Evidence(
            "ft8",
            Certainty.MEASURED,
            score_db(float(depth[good].max()) - self.CONTRAST_DB),
            {"signals": signals, "carries": "data"},
        )


SSTV_LINES = {  # seconds from one sync pulse to the next, and length of the pulse
    "martin-m1": (0.446446, 0.004862),
    "martin-m2": (0.226798, 0.004862),
    "scottie-s1": (0.428220, 0.009),
    "scottie-s2": (0.277692, 0.009),
    "scottie-dx": (1.050300, 0.009),
    "robot-36": (0.150, 0.0105),
    "robot-72": (0.300, 0.012),
    "pd-50": (0.388160, 0.020),
    "pd-90": (0.703040, 0.020),
    "pd-120": (0.508480, 0.020),
    "pd-160": (0.804416, 0.020),
    "pd-180": (0.754240, 0.020),
    "pd-240": (1.000, 0.020),
}
VIS_CODES = {44: "martin-m1", 60: "scottie-s1", 8: "robot-36", 12: "robot-72", 95: "pd-120"}


class Sstv:
    """Sync pulses 300 Hz below black at one of the known line times, or the header that names the
    mode.
    """

    name = "sstv"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("sstv",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "mode": Fact(words=frozenset(SSTV_LINES)),
        "through": Fact(words=frozenset({"fm", "sideband"})),
    }

    RATE = 2000.0  # of the frequency track
    LINES = 5

    def wants(self, candidate: Candidate) -> bool:
        return 700 <= candidate.width_hz <= 25_000 and _extent(candidate) >= 0.9

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        tracks: list[tuple[str, NDArray[np.floating]]] = []
        if subject.candidate.width_hz <= 7_000:
            spectrum = _transform(subject.iq, subject.rate_hz, 12.0, subject.pieces)
            freqs, power = spectrum.smooth(1_300.0, _reach(subject.candidate))
            track = self._track(spectrum, float(freqs[np.argmax(power)]), 1_700.0)
            # on the lower sideband the tones are upside down
            tracks += [("sideband", track), ("sideband", -track)]
        if subject.candidate.width_hz >= 4_000:
            step = subject.phase_step_hz - np.median(subject.phase_step_hz)
            limit = 2.5 * float(np.percentile(np.abs(step), 90))  # clicks
            pieces = [slice(p.start, min(p.stop, step.size)) for p in subject.pieces]
            sound = _transform(np.clip(step, -limit, limit), subject.rate_hz, 12.0, pieces)
            tracks.append(("fm", self._track(sound, 1_700.0, 1_500.0) + 1_700))
        for through, track in tracks:
            if track.size < 0.9 * self.RATE:
                continue
            mode, score = self._header(track, through == "fm")
            lines = self._lines(track, through == "fm")
            if lines:
                mode, score = lines
            if mode is not None:
                facts: dict[str, str] = {"through": through}
                if mode:
                    facts["mode"] = mode
                yield Evidence("sstv", Certainty.MEASURED, score, facts)
                return

    def _track(self, spectrum: _Spectrum, centre: float, width: float) -> NDArray[np.float64]:
        """The frequency of the one tone present, averaged over a millisecond."""
        rate = 4 * self.RATE
        tone = spectrum.cut(centre, width, rate)
        turn = tone[1:] * np.conj(tone[:-1])
        size = turn.size // 4 * 4
        turn = ndimage.uniform_filter1d(turn, 8)[:size:4]
        return np.angle(turn) * rate / (2 * np.pi)

    def _header(self, track: NDArray[np.floating], known: bool) -> tuple[str | None, float]:
        """Leader, break, leader, start bit, seven bits and parity, stop bit. "" is a mode without a
        name.
        """
        total = np.concatenate([[0.0], np.cumsum(track)])
        square = np.concatenate([[0.0], np.cumsum(track**2)])
        last = track.size - round(0.92 * self.RATE)
        if last <= 0:
            return None, 0.0
        at = np.arange(last)

        def mean(start_ms: float, stop_ms: float) -> NDArray[np.float64]:
            a, b = round(start_ms * self.RATE / 1000), round(stop_ms * self.RATE / 1000)
            return (total[at + b] - total[at + a]) / (b - a)

        leader, second = mean(10, 290), mean(320, 600)
        size = round(0.28 * self.RATE)
        spread = (
            square[at + round(0.29 * self.RATE)] - square[at + round(0.01 * self.RATE)]
        ) / size
        good = (spread - leader**2 < 60.0**2) & (np.abs(leader - second) < 25)
        if known:
            good &= np.abs(leader - 1900) < 60
        bits = np.stack([mean(615 + 30 * k, 635 + 30 * k) for k in range(10)]) - leader
        good &= (np.abs(bits[0] + 700) < 60) & (np.abs(bits[9] + 700) < 60)
        good &= np.all(np.abs(np.abs(bits[1:9] + 700) - 100) < 60, axis=0)
        ones = bits[1:9] < -700
        good &= ones.sum(axis=0) % 2 == 0
        if not good.any():
            return None, 0.0
        k = int(np.flatnonzero(good)[np.count_nonzero(good) // 2])
        code = int(np.dot(ones[:7, k], 1 << np.arange(7)))
        return VIS_CODES.get(code, ""), 0.5

    def _lines(self, track: NDArray[np.floating], known: bool) -> tuple[str, float] | None:
        best: tuple[str, float] | None = None
        for mode, (period, pulse) in SSTV_LINES.items():
            columns = round(period * self.RATE)
            count = int((track.size / self.RATE - 0.01) / period)
            if count < self.LINES:
                continue
            at = (np.arange(count)[:, None] + np.arange(columns) / columns) * period * self.RATE
            # the header, or the end of the picture, may cover some lines
            lines = track[np.rint(at).astype(int)]
            typical = np.median(lines, axis=0)
            size = max(3, round(pulse * self.RATE) - 2)
            level = ndimage.uniform_filter1d(typical, size, mode="wrap")
            sync = float(level.min())
            place = int(np.argmin(level))
            if known and abs(sync - 1200) > 60:
                continue
            low = typical < sync + 150
            width = int(low.sum())
            if not 0.5 * pulse <= width / self.RATE <= 1.6 * pulse + 0.001:
                continue
            distance = (np.arange(columns) - place + columns // 2) % columns - columns // 2
            if np.any(
                low & (np.abs(distance) > 2 * size + 2)
            ):  # a second pulse: not this line time
                continue
            outside = np.abs(distance) > width
            pulses = lines[:, np.abs(distance) <= size // 2].mean(axis=1)
            share = float(np.mean(np.abs(pulses - sync) < 90))
            black = float(np.percentile(typical[outside], 1))
            top = float(np.percentile(lines[:, outside], 95))
            if share < 0.7 or black < sync + 170 or not 350 < top - sync < 1_350:
                continue
            if best is None or share * count > best[1]:
                best = (mode, share * count)
        if best is None:
            return None
        return best[0], score_count(round(best[1]), self.LINES)


DETECTORS = (Cw(), Rtty(), Psk31(), Ft8(), Sstv())
