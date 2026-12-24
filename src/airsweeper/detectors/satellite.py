"""Meteor LRPT, Inmarsat-C, Iridium and 406 MHz emergency beacons.

Sources: SatDump's Meteor-M.json (offset QPSK at 72 and 80 ksymbol/s near 137 MHz); the FELCOM 12
manual and inmarsatc (1,200 symbol/s BPSK, 64 rows of 162 symbols in 8.64 s, each row led by one bit
of the unique word sent twice); gr-iridium (25 ksymbol/s, 16 preamble symbols, 12-symbol unique
words); Cospas-Sarsat C/S T.001 (160 ms carrier, biphase-L at 400 bit/s with 1.1 radian, frame
synchronisation, BCH(82,61) and BCH(38,26)).

A beacon is decoded when its 24 fixed bits match and its 21 check bits (33 in a long message) hold.
Fixed bits with at most two errors come up in noise once in 28,000 places and the check once in two
million more. A burst is searched at about 400 places, and only bursts of the right length that
start with a carrier are searched at all. Nothing a beacon says about itself is ever reported, not
even as content.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import cache
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact, score_count, score_db


def _longest(channel: Channel, seconds: float) -> NDArray[np.complex64]:
    piece = max(channel.pieces, key=lambda s: s.stop - s.start, default=slice(0, 0))
    return channel.iq[piece][: round(seconds * channel.rate_hz)]


def _shift(iq: NDArray, hz: float, rate_hz: float) -> NDArray:
    return iq * np.exp(-2j * np.pi * hz / rate_hz * np.arange(iq.size))


def _pulse(per_symbol: int, alpha: float, span: int) -> NDArray[np.float64]:
    """Root raised cosine with unit energy, span symbols long, made from its spectrum."""
    size = 64 * per_symbol
    f = np.abs(fft.fftfreq(size)) * per_symbol  # in symbol rates
    edge = np.clip((f - (1 - alpha) / 2) / alpha, 0, 1)
    taps = np.roll(fft.ifft(np.sqrt(0.5 + 0.5 * np.cos(np.pi * edge)) * (edge < 1)).real, size // 2)
    half = span * per_symbol // 2
    taps = taps[size // 2 - half : size // 2 + half + 1]
    return taps / np.sqrt(np.sum(taps**2))


class Lrpt:
    """Offset QPSK, squared, has two lines exactly two symbol rates apart. Plain QPSK has none."""

    name = "lrpt"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("lrpt",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"rate": Fact("symbols/s", 70_000, 82_000)}

    BAND_HZ = (136_900_000, 138_100_000)
    RATES = (72_000, 80_000)
    PART_S = (
        0.125  # short, because the signal drifts by up to 30 Hz a second as the satellite passes
    )
    PARTS = 16
    LINE_DB = 9.0

    def wants(self, candidate: Candidate) -> bool:
        inside = self.BAND_HZ[0] <= candidate.centre_hz <= self.BAND_HZ[1]
        return inside and 50_000 <= candidate.width_hz <= 240_000 and candidate.longest_s >= 0.5

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        rate = subject.rate_hz
        size = round(self.PART_S * rate)
        iq = _longest(subject, self.PART_S * self.PARTS)
        count = iq.size // size
        if count < 4 or rate < 200_000:
            return
        parts = iq[: count * size].reshape(count, size)
        # MSK at twice the rate has the same two lines, but a constant level. The fourth moment,
        # with the share of the noise taken out, is 1 for that and 1.13 for this signal
        level = np.abs(parts).astype(np.float64) ** 2
        noise = subject.noise_power
        signal = float(level.mean()) - noise
        fourth = float(np.mean(level**2)) - 4 * signal * noise - 2 * noise**2
        if signal <= 0 or fourth < 1.06 * signal**2:
            return
        power = np.abs(fft.fft(parts**2 * np.hanning(size), axis=1)) ** 2
        step = rate / size
        middle = np.arange(-round(40_000 / step), round(40_000 / step) + 1)  # twice the offset
        best: tuple[float, int, float] | None = None
        for symbols in self.RATES:
            apart = round(symbols / step)
            above, below = power[:, (middle + apart) % size], power[:, (middle - apart) % size]
            floor = np.median(np.concatenate([above, below], axis=1), axis=1)
            pair = np.minimum(above, below) / floor[:, None]
            places = np.argmax(pair, axis=1)
            heights = 10 * np.log10(pair[np.arange(count), places])
            steady = np.abs(places - np.median(places)) * step < 150
            share = float(np.mean(steady & (heights > self.LINE_DB)))
            height = float(np.median(heights))
            if share >= 0.7 and (best is None or height > best[0]):
                best = (height, symbols, share)
        if best:
            yield Evidence(
                "lrpt",
                Certainty.MEASURED,
                score_db(best[0] - self.LINE_DB),
                {"rate": best[1], "carries": "data"},
            )


STD_C_WORD = 0x07EACDDA4E2F28C2


class InmarsatC:
    """BPSK at 1,200 symbols/s with the unique word spread over the frame, two symbols in every 162."""

    name = "inmarsat-c"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("inmarsat-c",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "rate": Fact("symbols/s", 1_190, 1_210),
        "word_match": Fact("%", 0, 100),
    }

    BAND_HZ = (1_525_000_000, 1_559_000_000)
    SYMBOLS = 1_200
    SPS = 8
    ROW = 162
    ROWS_NEEDED = 23  # 46 symbols, nine tenths right, at 20,736 places: once in 100,000 recordings
    SHARE = 0.9

    def wants(self, candidate: Candidate) -> bool:
        inside = self.BAND_HZ[0] <= candidate.centre_hz <= self.BAND_HZ[1]
        return inside and candidate.width_hz <= 8_000 and candidate.duty > 0.05

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        iq = _longest(subject, 18.0)
        size = iq.size
        seconds = size / subject.rate_hz
        if seconds * self.SYMBOLS < self.ROW * (self.ROWS_NEEDED + 1):
            return
        spectrum = fft.fft(iq)
        rate = self.SYMBOLS * self.SPS
        points = round(seconds * rate)
        rate = points / seconds
        half = points // 2
        part = np.zeros(points, np.complex64)
        part[:half] = spectrum[:half]
        part[-half:] = spectrum[-half:]
        base = fft.ifft(part)
        # squaring removes the data; the line it leaves is at twice the offset
        squared = np.abs(fft.fft(base**2)) ** 2
        reach = round(4_000 * seconds)
        near = np.concatenate([squared[-reach:], squared[: reach + 1]])
        top = int(np.argmax(near))
        if near[top] < 40 * np.median(near):
            return
        base = _shift(base, (top - reach) / seconds / 2, rate)
        base = np.convolve(base, _pulse(self.SPS, 0.6, 8), mode="same")
        phase = -np.angle(
            np.sum(np.abs(base) ** 2 * np.exp(-2j * np.pi * np.arange(points) / self.SPS))
        )
        first = (phase / (2 * np.pi) * self.SPS) % self.SPS
        symbols = base[np.rint(np.arange(first, points - 1, rate / self.SYMBOLS)).astype(int)]
        soft = self._straighten(symbols)
        rows = soft.size // self.ROW
        word = np.array([(STD_C_WORD >> (63 - i)) & 1 for i in range(64)]) * 2 - 1
        grid = np.sign(soft[: rows * self.ROW].reshape(rows, self.ROW))
        grid = grid + np.roll(grid, -1, axis=1)  # each bit of the word is sent twice
        shifts = np.stack([word[(np.arange(rows) + s) % 64] for s in range(64)])
        match = np.abs(shifts @ grid[:, :-1]) / (2 * rows)  # 1 when every symbol agrees
        share = float(0.5 + 0.5 * match.max())
        if rows < self.ROWS_NEEDED or share < self.SHARE:
            return
        yield Evidence(
            "inmarsat-c",
            Certainty.MEASURED,
            score_count(round(2 * rows * share), 2 * self.ROWS_NEEDED),
            {"rate": self.SYMBOLS, "word_match": round(100 * share, 1), "carries": "data"},
        )

    @staticmethod
    def _straighten(symbols: NDArray) -> NDArray[np.float64]:
        """Follow the slow turn of the carrier over blocks of 40 symbols."""
        size = symbols.size // 40 * 40
        turn = np.angle(np.sum(symbols[:size].reshape(-1, 40) ** 2, axis=1))
        turn = np.unwrap(turn) / 2
        smooth = np.interp(np.arange(symbols.size), np.arange(turn.size) * 40 + 19.5, turn)
        return (symbols * np.exp(-1j * smooth)).real


IRIDIUM_WORDS = {
    "down": (0, 2, 2, 2, 2, 0, 0, 0, 2, 0, 0, 2),
    "up": (2, 2, 0, 0, 0, 2, 0, 0, 2, 0, 2, 2),
}


class Iridium:
    """Bursts that start with 16 fixed symbols and a unique word of 12."""

    name = "iridium"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("iridium",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "bursts": Fact("bursts", 0, 100_000),
        "burst_ms": Fact("ms", 0, 100),
        "direction": Fact(words=frozenset(IRIDIUM_WORDS)),
    }

    BAND_HZ = (1_616_000_000, 1_626_500_000)
    SYMBOLS = 25_000
    SPS = 8
    BURSTS_NEEDED = 2
    BURSTS_TRIED = 16
    MATCH = 0.75

    def wants(self, candidate: Candidate) -> bool:
        inside = self.BAND_HZ[0] - 40_000 <= candidate.centre_hz <= self.BAND_HZ[1] + 40_000
        return inside and 10_000 <= candidate.width_hz <= 120_000

    @staticmethod
    @cache
    def _starts() -> Mapping[str, NDArray[np.float64]]:
        out = {}
        for way, word in IRIDIUM_WORDS.items():
            lead = [0] * 16 if way == "down" else [2, 0] * 8
            levels = np.array([1.0 if turn == 0 else -1.0 for turn in [*lead, *word]])
            train = np.zeros(levels.size * Iridium.SPS)
            train[Iridium.SPS // 2 :: Iridium.SPS] = levels
            shaped = np.convolve(train, _pulse(Iridium.SPS, 0.4, 10), mode="same")
            out[way] = shaped / np.sqrt(np.sum(shaped**2))
        return out

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        rate = subject.rate_hz
        power = ndimage.uniform_filter1d(subject.envelope**2, max(3, round(0.0004 * rate)))
        noise = max(subject.noise_power, 1e-15)
        top = float(np.percentile(power, 99.5))
        if top < 2.5 * noise:
            return
        on = power > max(2.0 * noise, 0.25 * top)
        edges = np.flatnonzero(np.diff(np.concatenate([[0], on.view(np.int8), [0]])))
        starts, stops = edges[::2], edges[1::2]
        lengths = (stops - starts) / rate
        usable = (lengths > 0.0025) & (lengths < 0.03)
        if np.count_nonzero(usable) < self.BURSTS_NEEDED:
            return
        starts, lengths = starts[usable][: self.BURSTS_TRIED], lengths[usable][: self.BURSTS_TRIED]
        found: list[tuple[str, float, float]] = []
        for start, length in zip(starts, lengths, strict=True):
            match, way = self._match(subject.iq[max(0, start - round(0.0008 * rate)) :], rate)
            if match >= self.MATCH:
                found.append((way, match, float(length)))
        if len(found) < self.BURSTS_NEEDED:
            return
        ways = [way for way, _, _ in found]
        yield Evidence(
            "iridium",
            Certainty.MEASURED,
            score_count(len(found), self.BURSTS_NEEDED),
            {
                "bursts": len(found),
                "burst_ms": round(1000 * float(np.median([length for _, _, length in found])), 1),
                "direction": max(set(ways), key=ways.count),
            },
        )

    def _match(self, iq: NDArray[np.complex64], rate: float) -> tuple[float, str]:
        """Best correlation of the start of a burst with the fixed symbols, over time and frequency."""
        seconds = 0.0056  # room for the long preamble of 64 symbols
        part = iq[: round(seconds * rate)]
        if part.size < round(0.002 * rate):
            return 0.0, "down"
        target = self.SYMBOLS * self.SPS
        points = round(part.size * target / rate)
        spectrum = fft.fft(part)
        wide = np.zeros(points, np.complex64)
        half = min(points, part.size) // 2
        wide[:half], wide[-half:] = spectrum[:half], spectrum[-half:]
        fine = fft.ifft(wide)
        length = 28 * self.SPS
        energy = np.convolve(np.abs(fine) ** 2, np.ones(length), mode="valid")
        size = fft.next_fast_len(points + length)
        lines = fft.fft(fine, size)
        step = target / size
        shifts = np.arange(-round(8_000 / step), round(8_000 / step) + 1)
        moved = lines[(np.arange(size) + shifts[:, None]) % size].astype(np.complex64)
        best = (0.0, "down")
        for way, start in self._starts().items():
            template = np.conj(fft.fft(start, size)).astype(np.complex64)
            scores = np.abs(fft.ifft(moved * template, axis=1)[:, : energy.size]) ** 2 / energy
            best = max(best, (float(np.sqrt(scores.max())), way))
        return best


FIXED = tuple(int(b) for b in "111111111111111000101111")
FIXED_TEST = tuple(int(b) for b in "111111111111111011010000")
BCH_FIRST = 0b1001101101100111100011
BCH_SECOND = 0b1010100111001


def _remainder(bits: Iterable[int], polynomial: int) -> int:
    top = 1 << (polynomial.bit_length() - 1)
    value = 0
    for bit in bits:
        value = value << 1 | int(bit)
        if value & top:
            value ^= polynomial
    return value


class Beacon406:
    """A burst of 440 or 520 ms: carrier, then 112 or 144 bits of phase modulation."""

    name = "beacon-406"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("beacon-406",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "message": Fact(words=frozenset({"short", "long"})),
        "self_test": Fact(flag=True),
        "bursts": Fact("bursts", 0, 100),
    }

    BAND_HZ = (405_990_000, 406_110_000)
    CARRIER_S = 0.16
    BITS = 400.0

    def wants(self, candidate: Candidate) -> bool:
        inside = self.BAND_HZ[0] <= candidate.centre_hz <= self.BAND_HZ[1]
        return inside and candidate.width_hz <= 30_000 and candidate.on_air_s >= 0.1

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        rate = subject.rate_hz
        best: tuple[Certainty, bool, bool] | None = None
        count = 0
        for piece in subject.pieces:
            iq = subject.iq[piece]
            if iq.size < 0.4 * rate:
                continue
            power = ndimage.uniform_filter1d(np.abs(iq) ** 2, round(0.004 * rate))
            noise = max(subject.noise_power, 1e-15)
            level = noise + 0.3 * (float(power.max()) - noise)
            if level < 1.3 * noise:
                continue
            on = ndimage.binary_closing(power > level, np.ones(round(0.01 * rate)))
            edges = np.flatnonzero(np.diff(np.concatenate([[0], on.view(np.int8), [0]])))
            for start, stop in edges.reshape(-1, 2):
                if not 0.4 < (stop - start) / rate < 0.58:
                    continue
                # a few samples more, so that the last bit is whole
                result = self.burst(iq[start : stop + round(0.006 * rate)], rate)
                if result is None:
                    continue
                found = result[:3]
                count += 1
                if best is None or found[0] > best[0]:
                    best = found
        if best is None:
            return
        certainty, long, test = best
        yield Evidence(
            "beacon-406",
            certainty,
            score_count(count, 1),
            {
                "message": "long" if long else "short",
                "self_test": test,
                "bursts": count,
                "carries": "data",
            },
        )

    def burst(
        self, iq: NDArray[np.complex64], rate: float
    ) -> tuple[Certainty, bool, bool, NDArray[np.uint8], float] | None:
        """Return certainty, length flag, test flag, private bits and carrier offset."""
        lead = iq[round(0.01 * rate) : round((self.CARRIER_S - 0.01) * rate)]
        size = 8 * lead.size
        line = np.abs(fft.fft(lead * np.hanning(lead.size), size)) ** 2
        top = int(np.argmax(line))
        hz = fft.fftfreq(size, 1 / rate)[top]
        steady = _shift(lead, hz, rate)
        if np.abs(steady.mean()) ** 2 < 0.25 * np.mean(np.abs(steady) ** 2):
            return None
        # a biphase bit has no mean, so 45% of the carrier stays, and shows how its phase wanders
        turned = _shift(iq, hz, rate)
        size = round(0.02 * rate)
        turned = turned * np.exp(-1j * np.angle(ndimage.uniform_filter1d(turned, size)))
        total = np.concatenate([[0.0], np.cumsum(turned.imag)])
        size_total = np.concatenate([[0.0], np.cumsum(np.abs(turned))])
        best: tuple[float, NDArray[np.float64]] | None = None
        fixed = np.array([FIXED, FIXED_TEST]).T * 2.0 - 1.0
        for bit in rate / np.arange(396.0, 404.5, 1.0):  # the standard allows 1%
            starts = np.arange(0.15 * rate, 0.18 * rate, bit / 16)
            at = np.rint(starts[:, None] + np.arange(25) * bit).astype(int)
            middle = np.rint(starts[:, None] + (np.arange(24) + 0.5) * bit).astype(int)
            soft = 2 * total[middle] - total[at[:, :-1]] - total[at[:, 1:]]
            match = soft @ fixed / (size_total[at[:, -1:]] - size_total[at[:, :1]] + 1e-20)
            k, which = np.unravel_index(int(np.argmax(np.abs(match))), match.shape)
            places = starts[k] + np.arange(0, 144.5, 0.5) * bit
            places = np.rint(places[places < turned.size]).astype(int)
            whole = total[places]
            pairs = (whole.size - 1) // 2
            values = (
                2 * whole[1 : 2 * pairs : 2]
                - whole[0 : 2 * pairs - 1 : 2]
                - whole[2 : 2 * pairs + 1 : 2]
            )
            quality = float(np.abs(values).sum())
            if abs(match[k, which]) > 0.4 and (best is None or quality > best[0]):
                best = (quality, values * np.sign(match[k, which]))
        if best is None or best[1].size < 112:
            return None
        bits = (best[1] > 0).astype(np.uint8)
        wrong = [int(np.count_nonzero(bits[:24] != np.array(f))) for f in (FIXED, FIXED_TEST)]
        if min(wrong) > 2:
            return None
        long = bool(bits[24])
        good = _remainder(bits[24:106], BCH_FIRST) == 0
        if long:
            good = good and bits.size >= 144 and _remainder(bits[106:144], BCH_SECOND) == 0
        return (
            Certainty.DECODED if good else Certainty.MEASURED,
            long,
            wrong[1] < wrong[0],
            bits[: 144 if long else 112],
            float(hz),
        )


DETECTORS = (Lrpt(), InmarsatC(), Iridium(), Beacon406())
