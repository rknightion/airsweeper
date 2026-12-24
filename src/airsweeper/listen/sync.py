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
X2 = tuple(
    np.array([3.0 if x == "1" else -3.0 for x in word])
    for word in ("113131333331313331113311", "131331111333333311111131")
)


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
        for levels in X2:
            if len(radio.evenly(symbols.hits(levels), 144 * symbols.sps, symbols.sps)) >= 2:
                return "x2-tdma", False
    return None


def _first_sync(iq: IQ, name: str) -> int | None:
    """Locate the new format on its own frame grid in a mixed probe."""
    bank = receive(iq)
    if name == "dmr":
        reading = radio.read_dmr(bank)
        if not reading:
            return None
        wave, hits = radio.DMR, reading.hits
    elif name == "p25-1":
        units = radio.read_p25(bank)
        if not units:
            return None
        wave, hits = radio.P25, units.hits
    elif name in ("m17", "nxdn48", "nxdn96", "dpmr"):
        wave, word, period = {
            "m17": (radio.M17, radio.M17_STREAM, 192),
            "nxdn48": (radio.NARROW, radio.NXDN_SYNC, 192),
            "nxdn96": (radio.NXDN_WIDE, radio.NXDN_SYNC, 192),
            "dpmr": (radio.NARROW, radio.DPMR_SYNC, 384),
        }[name]
        symbols = bank.symbols(wave)
        levels = radio.levels_of(word)
        hits = symbols.fold(levels, period)
        if name == "m17" and hits:
            # The setup sync is the inverse of the stream sync, one frame earlier.
            expected = hits[0].at - period * wave.sps
            for hit in symbols.hits(levels):
                if abs(hit.at - expected) < wave.sps and hit.inner * hits[0].inner < 0:
                    return round(hit.at * RATE / wave.rate)
    else:
        wave, words, period = {
            "p25-2": (radio.P25_TWO, [radio.levels_of(radio.P25_TWO_SYNC)], 180),
            "ysf": (radio.DMR, [radio.levels_of(radio.YSF_SYNC)], 480),
            "dstar": (radio.DSTAR, [radio.DSTAR_DATA], 2016),
            "x2-tdma": (
                radio.DMR,
                list(X2),
                144,
            ),
        }[name]
        symbols = bank.symbols(wave)
        hits = radio.evenly(
            [hit for word in words for hit in symbols.hits(word, 0.8)], period * wave.sps, wave.sps
        )
        if name == "dstar" and hits:
            expected = hits[0].at - (31 + 660 + 72) * wave.sps
            for hit in symbols.hits(radio.DSTAR_START, 0.72):
                if abs(hit.at - expected) < wave.sps:
                    return round(hit.at * RATE / wave.rate)
    if not hits:
        return None
    return round(min(hit.at for hit in hits) * RATE / wave.rate)


def transmissions(iq: IQ, mode: str) -> Iterator[Transmission]:
    """Keep long and partial transmissions intact. Probe overlapping windows for a mode change."""
    for first, stop in stretches(iq):
        current = None
        for at in range(first, stop, 2 * RATE):
            found = recognise(iq[at : min(stop, at + 3 * RATE)], mode)
            if found:
                name, encrypted = found
                if current is not None and name != current.mode:
                    # A probe can still lock to the old format after the new one
                    # has started. Recheck the preceding hop with only the new
                    # sync. Keep acquisition samples on both sides of the split.
                    left = max(current.onset + 1, at - 2 * RATE)
                    right = min(stop, at + 3 * RATE)
                    # If the mixed probe has too few aligned frames, pass
                    # the full overlap to both decoders.
                    onset, first, previous_stop = at, left, min(stop, at + RATE)
                    for begin in (left, at):
                        sync = _first_sync(iq[begin:right], name)
                        if sync is not None:
                            onset = begin + sync
                            if begin == left:
                                first = max(left, onset - RATE // 4)
                                previous_stop = min(stop, onset + RATE // 4)
                            break
                    yield Transmission(
                        current.first,
                        previous_stop,
                        current.onset,
                        current.mode,
                        current.encrypted,
                    )
                    current = Transmission(first, stop, onset, name, encrypted)
                elif current is None:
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
