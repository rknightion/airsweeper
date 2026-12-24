"""Bound future context by slot length and keep ownership with the current window."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import replace
from datetime import datetime
from importlib import import_module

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
# A busy bank may emit four-second cores. Include the next two in
# recovery so a short transmission can span more than one boundary.
RIGHT = {**FUTURE, **dict.fromkeys(HISTORY, 1), **dict.fromkeys(CALLS, 8)}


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


def extended(
    stream: Iterable[Window], needed: dict[Tuning, float], calls: set[Tuning] | None = None
) -> Iterator[tuple[Window, Channel]]:
    pending: dict[Tuning, deque[Window]] = {}
    for frame in stream:
        _, tune, channel, _ = frame
        if tune not in needed:
            yield frame, channel
            continue
        parts = pending.setdefault(tune, deque())
        parts.append(frame)
        while parts and channel.times[-1].stop >= parts[0][2].times[-1].stop + needed[tune]:
            extended_channel = context(
                parts, max(needed[tune], 60) if calls and tune in calls else needed[tune]
            )
            yield parts.popleft(), extended_channel
    for tune, parts in pending.items():
        while parts:
            extended_channel = context(
                parts, max(needed[tune], 60) if calls and tune in calls else needed[tune]
            )
            yield parts.popleft(), extended_channel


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
