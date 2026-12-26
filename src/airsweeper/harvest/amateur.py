"""Bound future context by slot length and keep ownership with the current window."""

from __future__ import annotations

import mmap
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import replace
from datetime import datetime
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryFile

import numpy as np

from airsweeper.channel import Channel
from airsweeper.listen_devices import DEVICES
from airsweeper.model import Span

from .events import ANALOGUE
from .stream import Tuning

AMATEUR = {name for name, (family, _) in DEVICES.items() if family == "amateur"}
PERIOD = {
    "js8": 15,
    "js8-fast": 10,
    "js8-turbo": 6,
    "js8-slow": 30,
    "js8-ultra": 4,
    "ft8": 15,
    "ft4": 7.5,
    "msk144": 15,
    "jt4": 60,
    "jt9": 60,
    "jt65": 60,
    "q65": 60,
    "wspr": 120,
    "fst4": 60,
    "fst4w": 120,
}
LOOKAHEAD = (
    getattr(import_module("airsweeper.listen_amateur"), "SSTV_LOOKAHEAD_S", 296)
    if "sstv" in AMATEUR
    else 296
)
FUTURE = {**PERIOD, "sstv": LOOKAHEAD}

CALLS = ANALOGUE | {
    "auto",
    "dmr",
    "ysf",
    "dstar",
    "p25-1",
    "p25-2",
    "nxdn48",
    "nxdn96",
    "m17",
    "dpmr",
    "x2-tdma",
}

# The decoder timestamps the end of a checked frame. A stuffed 2 KiB
# packet at 300 bit/s can occupy more than a minute.
HISTORY = {
    **dict.fromkeys(CALLS, 60),
    "packet-300": 70,
    **dict.fromkeys(
        ("ardop", "packet-2400", "packet-2400-j", "packet-4800", "packet-19200", "packet-38400"), 20
    ),
}
RIGHT = {**FUTURE, **dict.fromkeys(HISTORY, 1)}


class FrameHistory:
    def __init__(self, seconds: int, *, adjacent: bool = False):
        self.adjacent = adjacent
        self.seconds = seconds
        self.previous: Channel | None = None

    def feed(self, core: Channel, extra: Channel) -> tuple[float, Channel]:
        """Prepend only contiguous history. Each frame end belongs to one core."""
        rate = core.rate_hz
        start = core.times[0].start
        stop = core.times[-1].stop
        owner = start
        prefix = core.iq[:0]
        past = self.previous
        if past is not None and past.rate_hz == rate:
            overlap = round((past.times[-1].stop - start) * rate)
            if 0 <= overlap < len(core.iq):
                owner = start + overlap / rate
                prefix = past.iq[: len(past.iq) - overlap]
        ahead = extra.iq if self.adjacent else extra.iq[: len(core.iq) + rate]
        samples = np.concatenate((prefix, ahead))
        end = len(prefix) + len(core.iq)
        tail = core.iq if self.adjacent else samples[max(0, end - self.seconds * rate) : end].copy()
        times = (Span(stop - len(tail) / rate, stop),)
        self.previous = Channel(
            replace(core.candidate, spans=times), rate, tail, times, core.noise_power
        )
        first = start - len(prefix) / rate
        times = (Span(first, first + len(samples) / rate),)
        return owner, Channel(
            replace(core.candidate, spans=times), rate, samples, times, core.noise_power
        )


type Window = tuple[int, Tuning, Channel, int]


def context(parts: deque[Window], seconds: float) -> Channel:
    """Join contiguous channel samples, dropping bank overlap and stopping at a gap."""
    original = parts[0][2]
    rate = original.rate_hz
    start = original.times[0].start
    limit = original.iq.size + round(seconds * rate)
    used = 0
    samples = []
    for _, _, piece, _ in parts:
        skip = used - round((piece.times[0].start - start) * rate)
        if skip < 0 or rate != piece.rate_hz:
            break
        part = piece.iq[skip : skip + limit - used]
        samples.append(part)
        used += part.size
        if used >= limit:
            break
    times = (Span(start, start + used / rate),)
    return Channel(
        replace(original.candidate, spans=times),
        rate,
        np.concatenate(samples),
        times,
        original.noise_power,
    )


def lookahead(core: Channel, seconds: float, adjacent: bool) -> float:
    times = core.times[0]
    if adjacent and times.start % 60 == 0:
        return max(seconds, times.start + 61 - times.stop)
    return seconds


def limit_context(core: Channel, extra: Channel, seconds: float) -> Channel:
    """Share a wider buffer without giving other readers a longer window."""
    if not seconds:
        return core
    rate = core.rate_hz
    size = core.iq.size + round(seconds * rate)
    if extra.iq.size <= size:
        return extra
    start = core.times[0].start
    times = (Span(start, start + size / rate),)
    return Channel(
        replace(core.candidate, spans=times), rate, extra.iq[:size], times, core.noise_power
    )


RESIDENT_LIMIT = 128 * 1024**2


def extended(
    stream: Iterable[Window],
    needed: dict[Tuning, float],
    calls: set[Tuning] | None = None,
    scratch: Path | None = None,
) -> Iterator[tuple[Window, Channel]]:
    """Let acquisition and squelch see the same minute on busy and quiet banks."""
    pending: dict[Tuning, deque[Window]] = {}
    resident = 0

    def ahead_for(tune: Tuning, core: Channel) -> float:
        return lookahead(core, needed[tune], calls is not None and tune in calls)

    def ready(tune: Tuning, parts: deque[Window]) -> tuple[Window, Channel]:
        nonlocal resident
        first = parts[0][2]
        if not isinstance(first.iq, np.memmap) and not isinstance(first.iq.base, mmap.mmap):
            resident -= first.iq.nbytes
        extra = context(parts, ahead_for(tune, first))
        return parts.popleft(), extra

    for frame in stream:
        minute, tune, channel, stop = frame
        if tune not in needed:
            yield frame, channel
            continue
        parts = pending.setdefault(tune, deque())
        if scratch and resident + channel.iq.nbytes > RESIDENT_LIMIT:
            # Unlinked, process-private spill. Each mapping disappears as
            # soon as the last core using it has been consumed.
            with TemporaryFile(dir=scratch) as f:
                f.write(memoryview(channel.iq).cast("B"))
                f.flush()
                # A busy minute can hold thousands of windows. The array owns
                # the mapping and never needs a descriptor for resizing it.
                buffer = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ, trackfd=False)
                mapped = np.ndarray(channel.iq.shape, dtype=channel.iq.dtype, buffer=buffer)
            channel = Channel(
                channel.candidate, channel.rate_hz, mapped, channel.times, channel.noise_power
            )
            frame = (minute, tune, channel, stop)
        elif not isinstance(channel.iq, np.memmap) and not isinstance(channel.iq.base, mmap.mmap):
            resident += channel.iq.nbytes
        parts.append(frame)
        while parts and channel.times[-1].stop >= parts[0][2].times[-1].stop + ahead_for(
            tune, parts[0][2]
        ):
            yield ready(tune, parts)
    for tune, parts in pending.items():
        while parts:
            yield ready(tune, parts)


def slots(channel: Channel, origin: str, mode: str, stop: float) -> Channel | None:
    """Only submit whole UTC slots whose first sample belongs to the current window."""
    period = PERIOD.get(mode)
    if not period:
        return channel
    epoch = datetime.fromisoformat(origin).timestamp()
    rate = channel.rate_hz
    start = channel.times[0].start
    first = round((epoch + start) * rate)
    size = round(period * rate)
    left = (-first) % size
    count = min(
        (len(channel.iq) - left) // size, (round((stop - start) * rate) - left + size - 1) // size
    )
    if count <= 0:
        return None
    end = left + count * size
    times = (Span(start + left / rate, start + end / rate),)
    return Channel(
        replace(channel.candidate, spans=times),
        rate,
        channel.iq[left:end],
        times,
        channel.noise_power,
    )
