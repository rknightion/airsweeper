"""Detectors for digital selective calling, the calling system of ships' radios (ITU-R M.493-16,
annex 1).

Each symbol has ten bits: seven of data and three that count the zeros among them. A call starts
with a phasing sequence of known symbols, sends every symbol twice, and ends with an error-check
character: the parity of all the others.

How often would noise pass? The longest channel is 20 seconds at 1200 baud, read at 4 timings:
96,000 places, or twice that when both ways up are tried. At each place at least 4 of the 14
phasing symbols must be right. Noise gives a chosen symbol 1 time in 1,024, so 4 of 14 come up
1,001 / 1,024^4 = 9e-10 of the time, or 2e-4 times a recording. Then every symbol of the call, 17
or more, must have right check bits in at least one of its two copies: 0.24 each, so 3e-11
together. The parity takes off another factor of 128. One call is therefore proof.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import reduce
from operator import xor
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.detectors.hdlc import Bits, heard, slices, to_rate, tones
from airsweeper.model import CARRIES, Candidate, Certainty, Evidence, Fact, score_count

PHASING = {**{2 * k: 125 for k in range(6)}, **{2 * k + 1: 111 - k for k in range(8)}}
NEEDED = 4  # phasing symbols before a call is read
SURE = 7  # phasing symbols that prove the system without a whole call
LONGEST = 40  # symbols in a call, each sent twice
FORMATS = {
    102: "area",
    112: "distress",
    114: "group",
    116: "all ships",
    120: "individual",
    123: "automatic",
}
CATEGORIES = {100: "routine", 106: "other", 108: "safety", 110: "urgency", 112: "distress"}
ENDS = {117, 122, 127}

FACTS: Mapping[str, Fact] = {
    "calls": Fact(unit="calls", low=0, high=100_000),
    "category": Fact(words=frozenset(CATEGORIES.values())),
    "carries": CARRIES,
}


@dataclass(frozen=True, slots=True)
class Call:
    kind: str
    category: str
    text: str


def symbols(bits: Bits) -> NDArray[np.int16]:
    """The symbol that starts at each bit, or -1 where its check bits are wrong."""
    size = bits.size - 9
    value, ones = np.zeros(size, np.int16), np.zeros(size, np.int16)
    for place in range(7):
        part = bits[place : place + size].astype(np.int16)
        value += part << place
        ones += part
    check = sum(bits[7 + k : 7 + k + size].astype(np.int16) << (2 - k) for k in range(3))
    return np.where(check == 7 - ones, value, np.int16(-1))


def phased(found: NDArray[np.int16]) -> NDArray[np.int16]:
    """How many phasing symbols are right if the message starts at each bit after the first 120."""
    count = np.zeros(max(0, found.size - 160), np.int16)
    for slot, value in PHASING.items():
        count += found[10 * slot : 10 * slot + count.size] == value
    return count


def read_call(found: NDArray[np.int16], start: int) -> Call | None:
    """The call whose first symbol is at start, if every symbol and the check character are right."""
    values: list[int] = []
    for place in range(LONGEST):
        first, second = start + 20 * place, start + 20 * place + 50
        copies = {int(found[at]) for at in (first, second) if at < found.size} - {-1}
        if len(copies) != 1:
            break
        values.append(copies.pop())
    for end in range(8, len(values) - 1):
        if values[end] in ENDS and reduce(xor, values[1 : end + 1]) == values[end + 1]:
            again = [start + 20 * (end + k) for k in (2, 3)]
            if any(at < found.size and found[at] == values[end] for at in again):
                return parse(values[1 : end + 1]) if values[0] == values[1] else None
    return None


def number(values: list[int]) -> str:
    return "".join(f"{value:02d}" for value in values)[:-1]


def parse(values: list[int]) -> Call | None:
    kind = FORMATS.get(values[0])
    if kind is None:
        return None
    addressed = values[0] not in (112, 116)
    at = 6 if addressed else 1
    category = 112
    if values[0] != 112:
        category = values[at]
        at += 1
    sender = values[at : at + 5]
    numbers = sender + (values[1:6] if addressed else [])
    if category not in CATEGORIES or len(sender) < 5 or max(numbers) > 99:
        return None
    to = f" to {number(values[1:6])}" if addressed else ""
    name = CATEGORIES[category]
    return Call(kind, name, f"{kind} call, {name}{to} from {number(sender)}")


def listen(streams: Iterable[Bits]) -> tuple[int, list[Call]]:
    """The best count of phasing symbols, and the calls read."""
    best = 0
    calls: list[tuple[int, Call]] = []
    for bits in streams:
        if bits.size < 200:
            continue
        found = symbols(bits)
        count = phased(found)
        if not count.size:
            continue
        best = max(best, int(count.max()))
        for start in (np.flatnonzero(count >= NEEDED) + 120).tolist():
            if any(abs(start - other) < 20 for other, _ in calls):
                continue
            call = read_call(found, start)
            if call:
                calls.append((start, call))
    return best, [call for _, call in sorted(calls, key=lambda item: item[0])]


def report(type_id: str, streams: Iterable[Bits]) -> Iterable[Evidence]:
    best, calls = listen(streams)
    if calls:
        categories = [call.category for call in calls]
        yield Evidence(
            type_id,
            Certainty.DECODED,
            score_count(len(calls), 1),
            {
                "calls": len(calls),
                "category": max(categories, key=categories.count),
                "carries": "control",
            },
            content=tuple(call.text for call in calls),
        )
    elif best >= SURE:
        facts = {"calls": 0, "carries": "control"}
        yield Evidence(type_id, Certainty.MEASURED, score_count(best, SURE), facts)


class DscVhf:
    name = "dsc-vhf"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("dsc-vhf",)
    needs = ()
    facts = FACTS

    def wants(self, candidate: Candidate) -> bool:
        return 5_000 <= candidate.width_hz <= 40_000 and candidate.on_air_s >= 0.2

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        on_air = heard(subject, 12.0, 0.2)
        if on_air.hz.size < 0.2 * on_air.rate:
            return
        audio = tones(np.clip(on_air.hz, -8000, 8000), on_air.rate, 1300.0, 2100.0, 1200.0)
        if audio is not None:
            streams = slices(audio, on_air.stretches, on_air.rate / 1200)
            yield from report("dsc-vhf", streams)


class DscMf:
    name = "dsc-mf"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("dsc-mf",)
    needs = ()
    facts = FACTS

    def wants(self, candidate: Candidate) -> bool:
        # a call lasts 6 seconds or more, but a weak one shows only here and there in the survey
        spans = candidate.spans
        return candidate.width_hz <= 6_000 and bool(spans) and spans[-1].stop - spans[0].start > 2.0

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        middle, share = self.middle(subject)
        if share < 0.2:
            return
        n = np.arange(subject.iq.size)
        turn = np.exp(-2j * np.pi * (middle / subject.rate_hz * n % 1.0)).astype(np.complex64)
        iq = to_rate(subject.iq * turn, subject.rate_hz, 1000)
        n = np.arange(iq.size)
        strength = []
        for tone in (-85.0, 85.0):
            mixed = iq * np.exp(-2j * np.pi * tone / 1000 * n)
            part = np.abs(np.convolve(mixed, np.full(10, 0.1), mode="same"))
            strength.append(part / max(float(np.percentile(part, 90)), 1e-12))
        level = strength[0] - strength[1]
        streams = [bits for one in slices(level, [], 10.0) for bits in (one, 1 - one)]
        yield from report("dsc-mf", streams)

    @staticmethod
    def middle(subject: Channel) -> tuple[float, float]:
        """The middle of the strongest pair of tones 170 Hz apart, and their share of the power."""
        rate = subject.rate_hz
        size = rate // 20
        blocks = subject.iq[: subject.iq.size // size * size].reshape(-1, size)
        power = np.mean(np.abs(np.fft.fft(blocks * np.hanning(size), axis=1)) ** 2, axis=0)
        power = np.fft.fftshift(power)
        reach = round(1500 / 20)
        near = power[size // 2 - reach : size // 2 + reach + 1]
        band = np.convolve(near, np.ones(5), mode="same")  # 100 Hz around each tone
        fine = np.interp(np.arange(0, near.size, 0.25), np.arange(near.size), band)
        apart = 34  # quarter steps of 20 Hz in 170 Hz
        pairs = np.minimum(fine[:-apart], fine[apart:])
        top = int(np.argmax(pairs))
        share = 2 * float(pairs[top]) / max(float(near.sum()), 1e-30)
        return ((top + apart / 2) / 4 - reach) * 20.0, share


DETECTORS = (DscVhf(), DscMf())
