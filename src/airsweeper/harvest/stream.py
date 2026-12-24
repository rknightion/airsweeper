"""Continuous channel cuts. No budget for strongest bursts and no random reads."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from scipy import fft

from airsweeper.channel import Channel, channel_rate, passband
from airsweeper.model import Candidate, Span
from airsweeper.sigmf import Meta, RecordingError, sequential_blocks

type IQ = NDArray[np.complex64]


@dataclass(frozen=True, order=True)
class Tuning:
    """A requested passband in Hz. Multiple detectors can share it."""

    centre: int
    width: int

    def covered(self, meta: Meta) -> bool:
        return 2 * abs(self.centre - meta.centre_hz) + self.width <= (
            meta.usable_hz or meta.rate_hz
        )


class Filter:
    def __init__(self, meta: Meta, tune: Tuning, size: int, minimum: int = 0) -> None:
        self.tune = tune
        self.busy = False
        self.rate = channel_rate(max(tune.width, minimum // 2), meta.rate_hz)
        self.bin = round((tune.centre - meta.centre_hz) * size / meta.rate_hz)
        taps = passband(tune.width, self.rate, meta.rate_hz, size)
        n = len(taps)
        self.indices = (np.rint(np.fft.fftfreq(n, 1 / n)).astype(np.int64) + self.bin) % size
        self.scale = float(np.sum(taps**2)) / size
        self.taps = taps * np.float32(n / size)
        self.parts: list[IQ] = []
        self.previous = np.empty(0, np.complex64)
        self.floor: list[float] = []

    @property
    def seconds(self) -> int:
        # Repeated header measurements need at least four seconds of context.
        if self.busy:
            return 2 if self.rate > 250_000 else 4
        if self.rate <= 50_000:
            return 60
        return 4 if self.rate <= 250_000 else 2

    def take(self, spectrum: IQ, start: int, duration: float, noise: float) -> None:
        trim = self.rate // 100
        phase = (start * self.bin) % len(spectrum) / len(spectrum)
        iq = fft.ifft(spectrum[self.indices] * self.taps, overwrite_x=True)
        iq *= np.complex64(np.exp(-2j * np.pi * phase))
        self.parts.append(iq[trim : trim + round(self.rate * duration)].copy())
        self.floor.append(noise * self.scale)

    def window(self, start: float) -> Channel | None:
        # Keep half a second of history for frames crossing a decoder window.
        if start % 60 == 0:
            self.previous = np.empty(0, np.complex64)
        iq = np.concatenate([self.previous, *self.parts])
        self.parts.clear()
        begin = start - self.previous.size / self.rate
        if self.rate > 50_000 or self.busy:
            self.previous = iq[-self.rate // 2 :].copy()
        noise = max(float(np.mean(self.floor)), 1e-20)
        self.floor.clear()
        if not iq.size:
            return None
        # A short pulse can disappear in a two-second mean. Use both a mean
        # and a peak over 5 ms steps, including the short final step.
        power = np.abs(iq) ** 2
        step = max(1, self.rate // 200)
        at = np.arange(0, iq.size, step)
        peak = np.max(np.add.reduceat(power, at) / np.minimum(step, iq.size - at))
        snr = 10 * math.log10(max(1e-10, float(peak) / noise))
        mean = 10 * math.log10(max(1e-10, float(power.mean()) / noise))
        centre, width = self.tune.centre, self.tune.width
        times = (Span(begin, begin + iq.size / self.rate),)
        candidate = Candidate(
            0, centre - width // 2, centre + width - width // 2, centre, mean, snr, 1, times
        )
        return Channel(candidate, self.rate, iq, times, noise)


def windows(
    path: Path,
    meta: Meta,
    tunings: set[Tuning],
    on_bytes: Callable[[bytes], None] | None = None,
    *,
    on_disk: Callable[[bytes], None] | None = None,
    blocks: Iterator[IQ] | None = None,
    on_iq: Callable[[IQ], None] | None = None,
    minimum: dict[Tuning, int] | None = None,
    job=None,
) -> Iterator[tuple[int, Tuning, Channel, int]]:
    """Yield each window and the raw stop sample. One FFT feeds all channel rates."""
    if meta.rate_hz % 1000 or meta.rate_hz > 50_000_000:
        raise RecordingError("expected a whole number of kS/s up to 50 MS/s")
    rate = meta.rate_hz
    guard, hop = rate // 100, rate // 10
    size = hop + 2 * guard
    minimum = minimum or {}
    if (
        sum(channel_rate(max(tune.width, minimum.get(tune, 0) // 2), rate) for tune in tunings)
        > 64_000_000
    ):
        raise RecordingError("too many simultaneous channels")
    bank = [Filter(meta, tune, size, minimum.get(tune, 0)) for tune in sorted(tunings)]
    if sum(f.rate for f in bank if f.rate <= 50_000) > 1_000_000:
        # Keep a busy bank in memory without reopening the recording by batch.
        for f in bank:
            f.busy = True
    carry = np.zeros(guard, np.complex64)
    first = 0
    # A sentinel flushes the right edge without a duplicate transform.
    for data in _with_tail(
        blocks
        if blocks is not None
        else sequential_blocks(path.parent, meta, hop, on_bytes, on_disk, job=job)
    ):
        if on_iq is not None and data.size:
            # A borrowed view, before overlap, mixing, FFT padding or the final sentinel.
            view = data.view()
            view.flags.writeable = False
            on_iq(view)
        buf = np.concatenate([carry, data])
        final = not data.size
        while buf.size >= size or (final and buf.size > guard):
            n = min(hop, buf.size - guard)
            block = buf[:size]
            if block.size < size:
                block = np.pad(block, (0, size - block.size))
            spectrum = fft.fft(block)
            # Median exponential power estimates the mean in white noise.
            noise = float(np.median(np.abs(spectrum[::17]) ** 2)) / (size * math.log(2))
            for f in bank:
                f.take(spectrum, first - guard, n / rate, noise)
            buf = buf[n:]
            start = first // (2 * rate) * 2
            first += n
            if first % (2 * rate) == 0 or (final and buf.size <= guard):
                for f in bank:
                    if first % (f.seconds * rate) and not (final and buf.size <= guard):
                        continue
                    channel = f.window(start // f.seconds * f.seconds)
                    if channel is not None:
                        yield start // 60, f.tune, channel, first
        carry = buf.copy()


def _with_tail(source: Iterator[IQ]) -> Iterator[IQ]:
    yield from source
    yield np.empty(0, np.complex64)
