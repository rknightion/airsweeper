"""Step 5: cut candidates out of a recording, each at a sample rate that suits its width."""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft, signal

from airsweeper.candidates import merge_spans
from airsweeper.model import Candidate, Measurements, Span
from airsweeper.sigmf import Reader
from airsweeper.survey import Survey

RATES = (25_000, 50_000, 100_000, 250_000, 500_000, 1_000_000, 2_400_000)
BASE = 25_000
WIDEST_HZ = 1_200_000
KEEP_S = 20.0  # at rates up to 50 kHz
KEEP_SAMPLES = 4_000_000  # above that
MEMORY = 512_000_000
PAD_S = 0.02


def channel_rate(width_hz: float, recording_rate: int) -> int:
    for rate in RATES:
        if rate >= 2 * width_hz and rate < recording_rate:
            return rate
    return recording_rate


class Channel:
    """One candidate, moved to 0 Hz and filtered. iq may join several times on air; see times."""

    def __init__(
        self,
        candidate: Candidate,
        rate_hz: int,
        iq: NDArray[np.complex64],
        times: tuple[Span, ...],
        noise_power: float,
        centre_hz: float | None = None,
    ) -> None:
        self.candidate = candidate
        self.rate_hz = rate_hz
        self.iq = iq
        self.times = times
        self.noise_power = noise_power
        self.centre_hz = candidate.centre_hz if centre_hz is None else centre_hz
        self._lines: dict[str, tuple[NDArray[np.float64], float]] = {}
        self._audio_cache: dict[str, tuple[float, NDArray[np.float32]]] = {}

    @property
    def seconds(self) -> float:
        return self.iq.size / self.rate_hz

    @cached_property
    def pieces(self) -> list[slice]:
        """The stretches of iq that are continuous in time."""
        out, position = [], 0
        for span in self.times:
            count = round(span.seconds * self.rate_hz)
            out.append(slice(position, min(position + count, self.iq.size)))
            position += count
        return out

    @cached_property
    def envelope(self) -> NDArray[np.float32]:
        return np.abs(self.iq)

    @cached_property
    def active(self) -> NDArray[np.bool_]:
        """Which samples are on air, judged over about a millisecond."""
        if not self.iq.size:
            return np.empty(0, bool)
        size = max(4, round(self.rate_hz * 0.0008))
        kernel = np.full(size, 1.0 / size, np.float32)
        power = signal.oaconvolve(self.envelope**2, kernel, mode="same")
        noise = max(self.noise_power, 1e-15)
        top = float(np.percentile(power, 98))
        if top < 2.5 * noise:  # perhaps on air for less than 2% of the time
            count = min(power.size, max(1, round(self.rate_hz * 0.004)))
            top = float(np.partition(power, -count)[-count:].mean())
            if top < 6 * noise:  # too weak to tell on from off
                return np.ones(self.iq.size, bool)
        return power > max(noise * 1.6, noise + 0.2 * (top - noise))

    @cached_property
    def active_iq(self) -> NDArray[np.complex64]:
        return self.iq[self.active]

    @cached_property
    def phase_step_hz(self) -> NDArray[np.float32]:
        turn = np.angle(self.iq[1:] * np.conj(self.iq[:-1]))
        return (turn * (self.rate_hz / (2 * np.pi))).astype(np.float32)

    @cached_property
    def snr(self) -> float:
        """Signal power over noise power inside the channel, while on air."""
        power = float(np.mean(self.envelope[self.active] ** 2)) if self.active.any() else 0.0
        return max(0.0, power / max(self.noise_power, 1e-15) - 1.0)

    def audio_fm(self, rate_hz: float) -> NDArray[np.float32]:
        """Discriminator output in Hz of deviation; zero when off air."""
        return self._audio_at("fm", rate_hz)

    def audio_am(self, rate_hz: float) -> NDArray[np.float32]:
        """Envelope less its mean, divided by its mean; zero when off air."""
        return self._audio_at("am", rate_hz)

    def _audio_at(self, kind: Literal["fm", "am"], rate_hz: float) -> NDArray[np.float32]:
        # Voice and tone detectors request the same rate. Retain only the last rate per kind.
        cached = self._audio_cache.get(kind)
        if cached is None or cached[0] != rate_hz:
            on = self.active
            if kind == "fm":
                audio = np.where(on[1:] & on[:-1], self.phase_step_hz, np.float32(0))
            else:
                mean = float(self.envelope[on].mean()) if on.any() else 1.0
                audio = np.where(on, self.envelope / max(mean, 1e-12) - 1.0, 0.0).astype(np.float32)
            cached = self._audio_cache[kind] = (rate_hz, _to_rate(audio, self.rate_hz, rate_hz))
        return cached[1].copy()  # one detector must not be able to change another's input

    def resampled(self, rate_hz: float) -> NDArray[np.complex64]:
        return _to_rate(self.iq, self.rate_hz, rate_hz)

    def _spectrum(self, kind: str) -> tuple[NDArray[np.float64], float]:
        if kind not in self._lines:
            if kind == "envelope":
                values = self.envelope**2
                values = np.where(self.active, values, 0)
            else:
                values = np.abs(np.diff(self.phase_step_hz))
                on = self.active[2:] & self.active[1:-1] & self.active[:-2]
                values = np.where(on, np.minimum(values, 4 * np.median(values)), 0)
            size = 2 ** max(8, min(16, int(np.log2(max(256, values.size // 4)))))
            size = min(size, values.size)
            freqs, power = signal.welch(
                values.astype(np.float32), self.rate_hz, nperseg=size, detrend="constant"
            )
            self._lines[kind] = (power + 1e-30, float(freqs[1]))
        return self._lines[kind]

    def line(self, kind: Literal["envelope", "transition"], hz: float, tol_hz: float) -> float:
        """Height in dB over its surroundings of a spectral line near hz.

        "envelope" looks at the squared envelope, "transition" at the size of changes in frequency. Digital signals
        show a line at their symbol rate in one or the other.
        """
        power, step = self._spectrum(kind)
        middle, reach = hz / step, max(1.0, tol_hz / step)
        low, high = int(max(1, middle - reach)), int(min(power.size, middle + reach + 1))
        around = int(max(30, 3 * reach))
        near = power[max(1, low - around) : high + around]
        if high <= low or near.size < 8:
            return 0.0
        return 10 * float(np.log10(power[low:high].max() / np.median(near)))

    @cached_property
    def measurements(self) -> Measurements:
        return measure(self)


def _to_rate(values: NDArray, from_hz: float, to_hz: float) -> NDArray:
    if from_hz == to_hz:
        return values
    whole = math.gcd(round(from_hz), round(to_hz))
    return signal.resample_poly(values, round(to_hz) // whole, round(from_hz) // whole)


def _occupied(channel: Channel, rate_hz: float, noise: float) -> tuple[float, float]:
    """Width that holds 99% of the power, and the share of power within 40 Hz of the strongest line."""
    size = 2 ** max(8, round(np.log2(rate_hz / 20)))
    count = channel.iq.size // size
    whole = channel.active[: count * size].reshape(count, size).mean(axis=1) > 0.9
    if whole.sum() >= 4:
        # joining stretches on air would put clicks between them, which look like extra width
        window = np.hanning(size).astype(np.float32)
        parts = channel.iq[: count * size].reshape(count, size)[whole] * window
        power = np.mean(np.abs(fft.fft(parts, axis=1)) ** 2, axis=0)
        power = power / (float(np.sum(window**2)) * rate_hz)
    else:
        iq = channel.active_iq if channel.active_iq.size >= 64 else channel.iq
        size = min(iq.size, size)
        _, power = signal.welch(iq, rate_hz, nperseg=size, return_onesided=False, detrend=False)
    density = noise / rate_hz
    power = np.fft.fftshift(power)
    power = np.where(power > 2 * density, power - density, 0)
    total = float(power.sum())
    if total <= 0:
        return 0.0, 0.0
    running = np.cumsum(power) / total
    step = rate_hz / size
    width = (np.searchsorted(running, 0.995) - np.searchsorted(running, 0.005) + 1) * step
    top = int(np.argmax(power))
    near = max(1, round(40 / step))
    return float(width), float(power[max(0, top - near) : top + near + 1].sum()) / total


def measure(channel: Channel) -> Measurements:
    """Describe a signal without naming it."""
    iq = channel.active_iq
    if iq.size < 64:
        iq = channel.iq
    full = iq.size == channel.iq.size
    noise = channel.noise_power
    envelope = channel.envelope if full else np.abs(iq)
    mean = max(float(envelope.mean()), 1e-12)
    # noise alone makes the envelope wobble; take that part out
    wobble = max(0.0, float(envelope.var()) - noise / 2) / mean**2
    occupied, carrier = _occupied(channel, channel.rate_hz, noise)
    smooth = max(1, round(channel.rate_hz / max(8 * occupied, 8000)))
    if full and smooth == 1:
        step = channel.phase_step_hz
    else:
        # Removing inactive samples joins IQ across gaps, so its phase steps differ.
        step = np.angle(iq[smooth:] * np.conj(iq[:-smooth])) * (
            channel.rate_hz / (2 * np.pi * smooth)
        )
    weight = envelope[smooth:] > 0.5 * mean
    step = step[weight] if weight.any() else step
    middle = float(np.median(step))
    deviation = float(np.percentile(np.abs(step - middle), 90))
    cv = float(np.sqrt(wobble))
    constant = cv < 0.25 and carrier < 0.9
    spans = channel.candidate.spans
    lengths = np.array([s.seconds for s in spans]) if spans else np.zeros(1)
    repeat = None
    if len(spans) >= 4:
        starts = np.diff([s.start for s in spans])
        typical = float(np.median(starts))
        if np.mean(np.abs(starts - typical) < 0.1 * typical) > 0.6:
            repeat = typical
    line_hz, line_db = _strongest_line(channel)
    marks = set()
    if carrier > 0.4:
        marks.add("carrier")
        if carrier < 0.97 and cv > 0.05:
            marks.add("sidebands")
    if constant:
        marks.add("constant_envelope")
    if len(spans) >= 8 and float(np.median(lengths)) < 0.02:
        marks.add("on_off")
    if 0.4 < cv < 0.65 and carrier < 0.2:
        marks.add("noise_like")
    return Measurements(
        occupied_hz=occupied,
        burst_s=float(np.median(lengths)),
        repeat_s=repeat,
        envelope_cv=cv,
        carrier_fraction=carrier,
        deviation_hz=deviation,
        levels=_levels(step - middle, deviation) if constant else 0,
        line_hz=line_hz,
        line_db=line_db,
        waveform=frozenset(marks),
    )


def _strongest_line(channel: Channel) -> tuple[float | None, float]:
    best: tuple[float | None, float] = (None, 0.0)
    if channel.iq.size < 2048:
        return best
    for kind in ("envelope", "transition"):
        power, step = channel._spectrum(kind)
        low = max(1, int(200 / step))
        high = min(power.size, int(1.2 * max(channel.candidate.width_hz, 2000) / step) + 1)
        if high - low < 16:
            continue
        ratio = power[low:high] / signal.medfilt(
            power[low:high], min(101, (high - low) // 2 * 2 - 1)
        )
        top = int(np.argmax(ratio))
        height = 10 * float(np.log10(max(ratio[top], 1e-9)))
        if height > max(12.0, best[1]):
            best = ((low + top) * step, height)
    return best


def _levels(step: NDArray[np.floating], deviation: float) -> int:
    """Number of separate frequencies the signal dwells on."""
    if deviation <= 0 or step.size < 500:
        return 0
    counts, _ = np.histogram(step, 64, (-1.6 * deviation, 1.6 * deviation))
    smooth = np.convolve(counts, np.hanning(7) / np.hanning(7).sum(), mode="same")
    peaks, _ = signal.find_peaks(smooth, prominence=0.12 * smooth.max())
    return min(8, len(peaks))


@dataclass(slots=True)
class _Job:
    candidate: Candidate
    rate: int
    segments: list[tuple[int, int]]  # in samples at the channel rate
    centre_bin: int
    tune_bin: int
    rotation: NDArray[np.complex64] | None
    taps: NDArray[np.float32]
    out: NDArray[np.complex64] | None = None


SLOW_HZ = 6000


def _segments(candidate: Candidate, seconds: float, rate: int) -> list[tuple[int, int]]:
    """Which stretches of time to keep: the longest times on air first, up to the budget."""
    budget = KEEP_S if rate <= 50_000 else KEEP_SAMPLES / rate
    if seconds <= budget:
        return [(0, int(seconds * rate))]
    pad = max(PAD_S, 0.1 * candidate.longest_s)
    spans = [
        Span(max(0.0, s.start - pad), min(seconds, s.stop + pad)) for s in candidate.spans
    ] or [Span(0.0, seconds)]
    kept: list[Span] = []
    # slow keying, such as Morse, has long gaps that belong to it
    gap = 1.0 if candidate.width_hz <= SLOW_HZ else 0.1
    for span in sorted(merge_spans(spans, gap), key=lambda s: s.seconds, reverse=True):
        if budget <= 0.01:
            break
        taken = min(span.seconds, budget)
        kept.append(Span(span.start, span.start + taken))
        budget -= taken
    kept.sort(key=lambda s: s.start)
    return [(int(s.start * rate), int(s.stop * rate)) for s in kept if s.seconds * rate >= 16]


def passband(width_hz: int, rate: int, input_rate: int, size: int) -> NDArray[np.float32]:
    """Raised cosine filter shared by candidate and continuous channel banks."""
    step = input_rate / size
    width = max(1.4 * width_hz, width_hz + 4000.0)
    width = min(width, 0.9 * rate)
    points = size * rate // input_rate
    offsets = np.abs(np.fft.fftfreq(points, 1.0 / points) * step)
    ramp = max(0.1 * width, 4 * step)
    taps = np.clip((width / 2 + ramp / 2 - offsets) / ramp, 0, 1)
    return (0.5 - 0.5 * np.cos(np.pi * taps)).astype(np.float32)


class Channeliser:
    """Overlap-save filter bank that makes only the channels asked for."""

    def __init__(self, reader: Reader, survey: Survey) -> None:
        self.reader = reader
        self.survey = survey
        self.rate = reader.meta.rate_hz
        self.quantum = self.rate // math.gcd(self.rate, BASE)
        self.count = 20 * fft.next_fast_len(max(1, round(50_000 / self.quantum)))
        self.size = self.quantum * self.count
        # Keep the original tuning grid independent of the FFT length. Shifting the
        # IQ by even part of a bin can move power across measurement bin edges.
        self.tune_size = self.quantum * max(20, 10 * round(100_000 / self.quantum))
        self.guard = self.count // 20  # quanta dropped at each end
        self.centre = reader.meta.centre_hz

    def job(self, candidate: Candidate) -> _Job:
        rate = channel_rate(candidate.width_hz, self.rate)
        offset = candidate.centre_hz - self.centre
        centre_bin = round(offset / (self.rate / self.size))
        tune_bin = round(offset / (self.rate / self.tune_size))
        taps = passband(candidate.width_hz, rate, self.rate, self.size)
        # Use the shared FFT at its own bin, then mix the fractional difference
        # at the channel rate. A common denominator avoids cancelling large offsets.
        residual = tune_bin * self.size - centre_bin * self.tune_size
        rotation = None
        if residual:
            turns = residual * self.rate / (self.tune_size * self.size * rate)
            rotation = np.exp(-2j * np.pi * turns * np.arange(taps.size)).astype(np.complex64)
        return _Job(
            candidate=candidate,
            rate=rate,
            segments=_segments(candidate, self.reader.meta.seconds, rate),
            centre_bin=centre_bin,
            tune_bin=tune_bin,
            rotation=rotation,
            taps=taps,
        )

    def run(self, candidates: Sequence[Candidate]) -> Iterator[Channel]:
        """Channels in the order asked for, a batch at a time, so that memory stays bounded."""
        batch: list[_Job] = []
        used = 0
        for candidate in candidates:
            job = self.job(candidate)
            size = 8 * sum(stop - start for start, stop in job.segments) + job.taps.nbytes
            if job.rotation is not None:
                size += job.rotation.nbytes
            if batch and used + size > MEMORY:
                yield from self._batch(batch)
                batch, used = [], 0
            batch.append(job)
            used += size
        if batch:
            yield from self._batch(batch)

    def _batch(self, jobs: list[_Job]) -> Iterator[Channel]:
        hop = self.count - 2 * self.guard
        total = self.reader.meta.samples
        for job in jobs:
            job.out = np.zeros(sum(b - a for a, b in job.segments), np.complex64)
        block = 0
        while block * hop * self.quantum < total:
            first = block * hop  # in quanta; this block gives output from here to first + hop
            wanted = [
                job
                for job in jobs
                if any(
                    a * self.rate < (first + hop) * self.quantum * job.rate
                    and b * self.rate > first * self.quantum * job.rate
                    for a, b in job.segments
                )
            ]
            if wanted:
                self._block(wanted, first, hop)
            block += 1
        for job in jobs:
            assert job.out is not None
            iq, job.out = job.out, None
            yield self._finish(job, iq)

    def _block(self, jobs: list[_Job], first: int, hop: int) -> None:
        begin = (first - self.guard) * self.quantum
        iq = self.reader.read(max(0, begin), self.size - max(0, -begin))
        if iq.size < self.size:
            padded = np.zeros(self.size, np.complex64)
            at = max(0, -begin)
            padded[at : at + iq.size] = iq
            iq = padded
        spectrum = fft.fft(iq)
        for job in jobs:
            assert job.out is not None
            points = job.taps.size
            index = (
                np.fft.fftfreq(points, 1.0 / points).astype(np.int64) + job.centre_bin
            ) % self.size
            part = fft.ifft(spectrum[index] * job.taps) * np.float32(points / self.size)
            # The ramp starts at zero in each block. Set its absolute phase at
            # the block origin, including the guard before the samples we keep.
            turns = (job.tune_bin * begin) % self.tune_size / self.tune_size
            part *= np.complex64(np.exp(-2j * np.pi * turns))
            if job.rotation is not None:
                part *= job.rotation
            guard = self.guard * self.quantum * job.rate // self.rate
            start = first * self.quantum * job.rate // self.rate
            stop = start + hop * self.quantum * job.rate // self.rate
            position = 0
            for a, b in job.segments:
                low, high = max(a, start), min(b, stop)
                if low < high:
                    job.out[position + low - a : position + high - a] = part[
                        guard + low - start : guard + high - start
                    ]
                position += b - a

    def _finish(self, job: _Job, iq: NDArray[np.complex64]) -> Channel:
        c = job.candidate
        width = float(np.sum(job.taps**2)) * self.rate / self.size
        density = self.survey.noise_density(c.centre_hz - width / 2, c.centre_hz + width / 2)
        return Channel(
            candidate=c,
            rate_hz=job.rate,
            iq=iq,
            times=tuple(Span(a / job.rate, b / job.rate) for a, b in job.segments),
            noise_power=density * width,
            centre_hz=self.centre + job.tune_bin * self.rate / self.tune_size,
        )
