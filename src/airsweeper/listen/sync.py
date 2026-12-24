"""Select decoders from sync words, independently of the frequency or band plan."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from airsweeper.channel import Channel
from airsweeper.detectors import fourfsk as radio
from airsweeper.listen.bank import IQ, RATE, stretches
from airsweeper.model import Candidate, Span

# X2-TDMA base and mobile voice sync, in the sign convention of dsd-fme.
# As in DMR, data sync has the opposite polarity.
X2 = ("113131333331313331113311", "131331111333333311111131")


@dataclass(frozen=True)
class Transmission:
    first: int
    stop: int
    onset: int
    mode: str
    encrypted: bool = False


def receive(iq: IQ) -> radio.Bank:
    spans = (Span(0, iq.size / RATE),)
    candidate = Candidate(-1, -5000, 5000, 0, 10, 0, 1, spans)
    return radio.Bank(Channel(candidate, RATE, iq, spans, 0))


def recognise(iq: IQ, mode: str = "auto") -> tuple[str, bool] | None:
    if iq.size < RATE // 40:
        return None
    bank = receive(iq)
    for reader in radio.SYNC_READERS:
        found = reader(bank)
        if found:
            evidence = found[0]
            name = evidence.type
            if name == "nxdn":
                name = "nxdn48" if evidence.facts["symbol_rate"] == 2400 else "nxdn96"
            if mode in ("auto", name):
                return name, bool(evidence.facts.get("encrypted"))
    if mode in ("auto", "x2-tdma"):
        symbols = bank.symbols(radio.DMR)
        for sync in X2:
            levels = np.array([3.0 if x == "1" else -3.0 for x in sync])
            if len(radio.evenly(symbols.hits(levels), 144 * symbols.sps, symbols.sps)) >= 2:
                return "x2-tdma", False
    return None


def transmissions(iq: IQ, mode: str) -> Iterator[Transmission]:
    """Keep long and partial transmissions intact. Probe overlapping windows for a mode change."""
    for first, stop in stretches(iq):
        current = None
        for at in range(first, stop, 2 * RATE):
            found = recognise(iq[at : min(stop, at + 3 * RATE)], mode)
            if found:
                name, encrypted = found
                if current is not None and name != current.mode:
                    yield Transmission(
                        current.first, at, current.onset, current.mode, current.encrypted
                    )
                    first = at
                    current = None
                if current is None:
                    # Date the start from the received envelope, before the decoder's acquisition delay.
                    head = iq[first : min(stop, at + 3 * RATE)]
                    size = RATE // 1000
                    rows = head[: head.size // size * size].reshape(-1, size)
                    power = (np.abs(rows) ** 2).mean(axis=1)
                    high = float(np.percentile(power, 90))
                    onset = first + int(np.argmax(power > high * 0.45)) * size
                    current = Transmission(first, stop, onset, name, encrypted)
                elif encrypted:
                    current = Transmission(first, stop, current.onset, name, True)
            if at + 3 * RATE >= stop:
                break
        if current:
            yield current
