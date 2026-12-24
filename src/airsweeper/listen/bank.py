"""Streaming overlap-save channel bank. All frequencies share each forward transform."""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from typing import BinaryIO

import numpy as np
from numpy.typing import NDArray
from scipy import fft

from airsweeper.listen.recordings import Cut
from airsweeper.sigmf import DTYPES

RATE = 48000
type IQ = NDArray[np.complex64]


def _read(cut: Cut, stream: BinaryIO | zstd.ZstdFile, count: int) -> IQ:
    dtype = DTYPES[cut.datatype]
    size = 2 * dtype.itemsize
    raw = stream.read(count * size)
    if len(raw) % size:
        raise ValueError(f"incomplete sample in {cut.data}")
    data = np.frombuffer(raw, dtype).astype(np.float32)
    if cut.datatype == "cu8":
        data -= 127.5
    data *= 1 / cut.scale
    return data.view(np.complex64)


def _blocks(cut: Cut, count: int) -> Iterator[IQ]:
    """Read ahead one batch. Never reopen or decompress the band for each channel."""
    with ExitStack() as stack:
        raw = stack.enter_context(cut.data.open("rb"))
        start = cut.first
        stream: BinaryIO | zstd.ZstdFile = raw
        compressed = raw.peek(4)[:4] == b"\x28\xb5\x2f\xfd"
        if cut.compressed and not compressed:
            raise ValueError("invalid compressed samples")
        if compressed:
            if cut.frames:
                second, start = divmod(start, cut.rate)
                if second >= len(cut.frames):
                    raise ValueError("incomplete frame index")
                raw.seek(cut.frames[second])
            stream = stack.enter_context(zstd.ZstdFile(raw, "rb"))
        if start:
            stream.seek(start * 2 * DTYPES[cut.datatype].itemsize)
        left = None if cut.stop is None else cut.stop - cut.first
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(
                _read, cut, stream, min(count, left) if left is not None else count
            )
            while True:
                data = future.result()
                if not data.size:
                    if left and (cut.known_end or cut.frames or stream is raw):
                        raise ValueError(f"{cut.data} ended early")
                    break
                if left is not None:
                    left -= data.size
                    if not left:
                        yield data
                        break
                future = pool.submit(
                    _read, cut, stream, min(count, left) if left is not None else count
                )
                yield data


def channels(
    cut: Cut, wanted: Sequence[int], workers: int, output_rate: int = RATE
) -> Iterator[IQ]:
    """Like Channeliser._block, with overlap retained across sequential zstd reads."""
    rate = cut.rate
    quantum = rate // math.gcd(rate, output_rate)
    guard = max(1, round(rate / 1000 / quantum)) * quantum
    size = 8 * guard
    hop = size - 2 * guard
    batch = max(1, 2_000_000 // hop)
    points = size * output_rate // rate
    trim = points // 8
    bins = np.fft.fftfreq(points, 1 / points).astype(np.int64)
    hz = bins * rate / size
    # Keep a shoulder outside the voice band to distinguish noise from a weak call.
    if output_rate in (RATE, 240000):
        edge, shoulder = (105000, 10000) if output_rate == 240000 else (10500, 2000)
        taper = np.clip((min(edge, rate / 2) - np.abs(hz)) / shoulder, 0, 1)
    else:
        edge = np.minimum(output_rate / 2, rate / 2 - abs(np.asarray(wanted) - cut.centre))
        taper = np.clip((edge[:, None] - np.abs(hz)) / (0.05 * output_rate), 0, 1)
    taps = ((0.5 - 0.5 * np.cos(np.pi * taper)) * points / size).astype(np.float32)
    centres = np.rint((np.array(wanted) - cut.centre) * size / rate).astype(np.int64)
    indices = (centres[:, None] + bins) % size
    carry = np.zeros(guard, np.complex64)
    first = -guard
    for data in _blocks(cut, batch * hop):
        buf = np.concatenate([carry, data])
        blocks = max(0, (buf.size - size) // hop + 1)
        if blocks:
            frames = np.lib.stride_tricks.sliding_window_view(buf, size)[::hop]
            spectrum = fft.fft(frames, axis=-1, workers=workers)
            part = fft.ifft(spectrum[:, indices] * taps, axis=-1, workers=workers, overwrite_x=True)
            # Correct the phase of each local oscillator at each overlap-save boundary.
            phase = ((first + np.arange(blocks) * hop)[:, None] * centres) % size
            part = part[:, :, trim:-trim]
            part *= np.exp((-2j * np.pi / size) * phase).astype(np.complex64)[:, :, None]
            yield part.transpose(1, 0, 2).reshape(len(wanted), -1)
            first += blocks * hop
        carry = buf[blocks * hop :].copy()
    remaining = round((carry.size - guard) * output_rate / rate)
    if remaining > 0:
        spectrum = fft.fft(np.pad(carry, (0, size - carry.size)))
        part = fft.ifft(spectrum[indices] * taps, axis=-1, workers=workers)
        part *= np.exp((-2j * np.pi / size) * (first * centres % size)).astype(np.complex64)[
            :, None
        ]
        yield part[:, trim : trim + remaining]


def extract(
    cut: Cut, wanted: Sequence[int], folder: Path, workers: int, output_rate: int = RATE
) -> list[Path]:
    paths = [folder / f"{hz}.iq" for hz in wanted]
    with ExitStack() as stack:
        files = [stack.enter_context(path.open("wb")) for path in paths]
        for block in channels(cut, wanted, workers, output_rate):
            for file, iq in zip(files, block, strict=True):
                file.write(iq.tobytes())
    return paths


def stretches(iq: IQ) -> Iterator[tuple[int, int]]:
    """Only split on sustained silence or broad, noise-like samples.

    A constant-envelope transmission can fill the entire recording. Never use
    a percentile of its own level as the noise floor. Keep 250 ms either side.
    """
    width = RATE // 50
    active = []
    for begin in range(0, iq.size, width * 500):
        chunk = iq[begin : begin + width * 500]
        rows = chunk[: chunk.size // width * width].reshape(-1, width)
        if not rows.size:
            break
        power = np.abs(rows) ** 2
        mean = power.mean(axis=1)
        # In complex Gaussian noise the variance of power is its mean squared.
        # Require both noise-like power and low coherence at a 2-sample lag.
        corr = np.abs((rows[:, 2:] * rows[:, :-2].conj()).mean(axis=1))
        on = (power.var(axis=1) < 0.75 * mean**2) | (corr > 0.48 * mean)
        active.extend((np.flatnonzero(on) + begin // width).tolist())
    if iq.size % width:
        active.append(iq.size // width)
    if not active:
        return
    first = last = active[0]
    pad = RATE // 4
    for row in active[1:]:
        if (row - last - 1) * width > 2 * pad:
            yield max(0, first * width - pad), min(iq.size, (last + 1) * width + pad)
            first = row
        last = row
    yield max(0, first * width - pad), min(iq.size, (last + 1) * width + pad)
