"""Select decoders from sync words, independently of the frequency or band plan."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from airsweeper.channel import Channel
from airsweeper.detectors import fourfsk as radio
from airsweeper.listen.bank import IQ, RATE, stretches
from airsweeper.model import Candidate, Certainty, Span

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
    encrypted: bool | None = None


def receive(iq: IQ, *, mixed: bool = False) -> radio.Bank:
    spans = (Span(0, iq.size / RATE),)
    candidate = Candidate(-1, -5000, 5000, 0, 10, 0, 1, spans)
    return radio.Bank(Channel(candidate, RATE, iq, spans, 0), mixed=mixed)


@dataclass(frozen=True)
class Grid:
    mode: str
    first: int
    last: int
    checked: bool
    strength: float
    encrypted: bool | None = None
    previous_call_last: int | None = None


def _grids(
    name: str,
    hits: list[radio.Hit],
    wave: radio.Waveform,
    at: int,
    checked: bool = False,
    encrypted: bool | None = None,
    previous_call_last: int | None = None,
) -> Iterator[Grid]:
    # Two calls can share a frame phase on either side of a different
    # transmission. Keep breaks longer than even a D-STAR sync period until
    # we know whether another format occupied them.
    ordered = sorted(hits, key=lambda h: h.at)
    start = 0
    for i, hit in enumerate(ordered, 1):
        if i < len(ordered) and ordered[i].at - hit.at < wave.rate / 2:
            continue
        yield Grid(
            name,
            at + round(ordered[start].at * RATE / wave.rate),
            at + round(hit.at * RATE / wave.rate),
            checked,
            float(np.median([abs(h.match) for h in ordered[start:i]])),
            encrypted,
            previous_call_last if start == 0 else None,
        )
        start = i


def _p25_grids(bank: radio.Bank, match: radio.Reading, at: int) -> Iterator[Grid]:
    # An HDU starts a call, a TDU ends one. Between them each voice
    # LDU occupies 864 symbols. A new clock can also mark a late entry.
    reading = radio.read_p25(bank)
    if not reading:
        return
    symbols = bank.symbols(match.wave)
    parts: list[list[tuple[radio.Hit, int]]] = [[]]
    for hit, unit in reading.units:
        if parts[-1]:
            previous, kind = parts[-1][-1]
            gap = (hit.at - previous.at) / match.wave.sps
            clock_changed = (
                kind in (5, 10) and unit in (5, 10) and abs(gap - 864 * round(gap / 864)) > 2
            )
            if unit == 0 or kind in (3, 15) or clock_changed:
                parts.append([])
        parts[-1].append((hit, unit))
    previous_call_last = None
    for part in parts:
        yield from _grids(
            "p25-1",
            [h for h, _ in part],
            match.wave,
            at,
            True,
            radio._p25_cipher(symbols, part),
            previous_call_last,
        )
        previous_call_last = at + round(part[-1][0].at * RATE / match.wave.rate)


def _m17_grids(bank: radio.Bank, match: radio.Reading, at: int) -> Iterator[Grid]:
    # Folding returns only the strongest stream clock in a probe. Check
    # either side separately when there is room for another stream.
    hits = match.hits
    symbols = bank.symbols(match.wave)
    expected = hits[0].at - 192 * symbols.sps
    if expected >= 0:
        setup = [
            h
            for h in symbols.hits(radio.levels_of(radio.M17_STREAM))
            if abs(h.at - expected) <= symbols.sps and h.inner * hits[0].inner < 0
        ]
        hits = setup + hits
    facts = match.evidence.facts
    encrypted = bool(facts["encrypted"]) if "encrypted" in facts else None
    yield from _grids("m17", hits, match.wave, at, True, encrypted)
    first = round(hits[0].at * RATE / match.wave.rate)
    stop = round((hits[-1].at + 192 * symbols.sps) * RATE / match.wave.rate)
    for start, end in ((0, first), (stop, bank.iq.size)):
        if end - start >= RATE // 5:
            yield from recognise(bank.iq[start:end], "m17", at + start)


def recognise(iq: IQ, mode: str = "auto", at: int = 0) -> list[Grid]:
    """All supported frame grids in one probe, in recording sample order."""
    if iq.size < RATE // 40:
        return []
    bank = receive(iq, mixed=True)
    grids = []
    for name, reader in radio.SYNC_READERS.items():
        if mode not in ("auto", name):
            continue
        for match in reader(bank) or ():
            hits = match.hits
            evidence = match.evidence
            if name == "p25-1" and evidence.certainty == Certainty.DECODED:
                grids.extend(_p25_grids(bank, match, at))
                continue
            if name == "m17":
                grids.extend(_m17_grids(bank, match, at))
                continue
            grids.extend(
                _grids(
                    name,
                    hits,
                    match.wave,
                    at,
                    evidence.certainty == Certainty.DECODED,
                    bool(evidence.facts["encrypted"]) if "encrypted" in evidence.facts else None,
                )
            )
    if mode in ("auto", "x2-tdma"):
        symbols = bank.symbols(radio.DMR)
        for levels in X2:
            hits = radio.evenly(symbols.hits(levels), 144 * symbols.sps, symbols.sps)
            if len(hits) >= 2:
                grids.extend(_grids("x2-tdma", hits, radio.DMR, at))
    return sorted(grids, key=lambda g: g.first)


def _runs(iq: IQ, mode: str, first: int, stop: int) -> list[Grid]:
    accepted: list[Grid] = []
    for at in range(first, stop, 2 * RATE):
        grids = recognise(iq[at : min(stop, at + 3 * RATE)], mode, at)
        for grid in grids:
            # Incidental slot syncs can occur in another frame train. Ignore
            # only weaker, unchecked matches within its span. Keep comparable
            # overlaps and any grid with independent checks.
            if not grid.checked and any(
                other.first <= grid.first + RATE // 5
                and other.last >= grid.last - RATE // 5
                and other.mode != grid.mode
                and other.strength > grid.strength + 0.08
                for other in grids
            ):
                continue
            accepted.append(grid)
        if at + 3 * RATE >= stop:
            break

    # The same grid can appear in several overlapping probes. Keep it
    # together unless a different transmission intervened in the gap.
    runs: list[Grid] = []
    latest: dict[str, int] = {}
    for grid in sorted(accepted, key=lambda g: g.first):
        index = latest.get(grid.mode)
        changed = (
            index is not None
            and grid.mode in ("m17", "p25-1")
            and runs[index].encrypted is not None
            and grid.encrypted is not None
            and runs[index].encrypted != grid.encrypted
        )
        # A checked P25 break stands even without a privacy reading. A second
        # probe can see the same break after we have already started the new run.
        new_call = (
            index is not None
            and grid.previous_call_last is not None
            and runs[index].first <= grid.previous_call_last
        )
        if (
            index is None
            or changed
            or new_call
            or (index != len(runs) - 1 and runs[index].last < runs[-1].first)
        ):
            latest[grid.mode] = len(runs)
            runs.append(grid)
        else:
            old = runs[index]
            runs[index] = Grid(
                old.mode,
                old.first,
                max(old.last, grid.last),
                old.checked or grid.checked,
                max(old.strength, grid.strength),
                old.encrypted if grid.encrypted is None else bool(old.encrypted or grid.encrypted),
            )
    return runs


def transmissions(iq: IQ, mode: str) -> Iterator[Transmission]:
    """Keep acquisition samples and any ambiguous overlap for both decoders."""
    for first, stop in stretches(iq):
        runs = _runs(iq, mode, first, stop)
        for i, run in enumerate(runs):
            pad = RATE // 2 if run.mode == "dstar" else RATE // 4
            if i == 0:
                left = first
                head = iq[first : min(stop, run.first + RATE // 10)]
                size = RATE // 1000
                rows = head[: head.size // size * size].reshape(-1, size)
                power = (np.abs(rows) ** 2).mean(axis=1)
                high = float(np.percentile(power, 90))
                onset = first + int(np.argmax(power > high * 0.45)) * size
                # A steady unmodulated carrier may precede the first sync by minutes.
                if run.first - onset > RATE:
                    onset = run.first
            else:
                onset = run.first
                left = max(first, run.first - pad)
            right = (
                stop if i + 1 == len(runs) else min(stop, max(run.last, runs[i + 1].first) + pad)
            )
            # Acquisition overlap is useful across formats but would mix two
            # calls with different privacy indications on the same waveform.
            if i and runs[i - 1].mode == run.mode:
                left = run.first
            if i + 1 < len(runs) and runs[i + 1].mode == run.mode:
                right = runs[i + 1].first
            yield Transmission(left, right, onset, run.mode, run.encrypted)
