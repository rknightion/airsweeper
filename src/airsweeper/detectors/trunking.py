"""Control channels of trunked radio: DMR tier III, P25, MPT 1327, EDACS and SmartNet.

DMR tier III follows ETSI TS 102 361-4 V1.11.1 and P25 follows TIA-102.BAAA-A. MPT 1327 framing and
check bits were read from the multimon-ng decoder, EDACS from dsd-fme and SmartNet from op25. EDACS
and SmartNet are proprietary, so there is no standard to hold those two against.
"""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np
from scipy import signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.detectors.fourfsk import (
    P25,
    P25_CONTROL,
    Bank,
    Floats,
    Hit,
    Symbols,
    Waveform,
    crc16,
    data_symbols,
    evenly,
    low_pass,
    number,
    one_symbol,
    read_dmr,
    read_p25,
    tier3_blocks,
    wants_narrow,
)
from airsweeper.model import Candidate, Certainty, Evidence, Fact, score_count


def _named(
    name: str, count: int, needed: int, baud: int, deviation: float, decoded: bool = True
) -> tuple[Evidence, ...]:
    facts: dict[str, float | str | bool] = {
        "symbol_rate": baud,
        "deviation": deviation,
        "carries": "control",
    }
    certainty = Certainty.DECODED if decoded else Certainty.MEASURED
    return (Evidence(name, certainty, score_count(count, needed), facts),)


def _dmr_tier3(bank: Bank) -> tuple[Evidence, ...] | None:
    reading = read_dmr(bank)
    if reading is None:
        return None
    blocks = tier3_blocks(reading)
    # two 16-bit checksums that pass and both carry one of two opcodes out of 64
    if blocks < 2:
        return None
    return _named("dmr-tier3", blocks, 2, 4800, 3 * _spacing(reading.hits))


def _spacing(hits: Iterable[Hit]) -> float:
    return float(np.median([abs(hit.inner) for hit in hits]))


# ---------------------------------------------------------------- P25

# TIA-102.BAAA-A 7.3: rows are the previous dibit, columns the present one
TRELLIS = np.array([[0, 15, 12, 3], [4, 11, 8, 7], [13, 2, 1, 14], [9, 6, 5, 10]])
# levels of the two symbols that carry each point of the constellation
POINTS = np.array(
    [
        [1, -1], [-1, -1], [3, -3], [-3, -3], [-3, -1], [3, -1], [-1, -3], [1, -3],
        [-3, 3], [3, 3], [-1, 1], [1, 1], [1, 3], [-1, 3], [3, 1], [-3, 1],
    ]
)  # fmt: skip
ORDER = np.concatenate([np.arange(start, 49, 4) for start in range(4)])


def trellis_decode(levels: Floats) -> np.ndarray:
    """The 96 bits of a signalling block from its 98 symbols."""
    pairs = np.empty((49, 2))
    pairs[ORDER] = levels.reshape(49, 2)
    error = np.sum((pairs[:, None, :] - POINTS) ** 2, axis=2)
    cost = np.array([0.0, 1e9, 1e9, 1e9])
    came = np.empty((49, 4), np.int64)
    for step in range(49):
        ways = cost[:, None] + error[step][TRELLIS]
        came[step] = np.argmin(ways, axis=0)
        cost = ways.min(axis=0)
    state, out = 0, []
    for step in range(48, -1, -1):
        out.append(state)
        state = int(came[step, state])
    dibits = np.array(out[::-1][:48])
    return np.stack([dibits >> 1, dibits & 1], axis=1).ravel()


def _p25_control(bank: Bank) -> tuple[Evidence, ...] | None:
    reading = read_p25(bank)
    if reading is None:
        return None
    control = [hit for hit, unit in reading.units if unit == P25_CONTROL]
    # a traffic channel sends such a unit now and then
    if len(control) < 3 or len(control) <= 0.5 * len(reading.units):
        return None
    symbols = bank.symbols(P25)
    passed = 0
    for hit in control[:24]:
        for block in range(3):
            at, first = data_symbols(56 + 98 * block, 98)
            levels = symbols.read(hit, first, int(at[-1]) + 1)
            if levels is None:
                break
            bits = trellis_decode(levels[at])
            if crc16(bits[:80]) ^ 0xFFFF != number(bits[80:]):
                continue
            passed += 1
            if bits[0]:  # the last block of its unit
                break
    if passed < 2:
        return None
    return _named("p25-control", passed, 2, 4800, symbols.deviation(control))


# ---------------------------------------------------------------- MPT 1327

# The tones of 1,200 and 1,800 Hz are a carrier of 1,500 Hz moved by 300 Hz either way.
MPT = Waveform(1200, 20, 5500, one_symbol(1200), (180, 420))
MPT_SYNC = 0xC4D7


def _signs(value: int, size: int) -> Floats:
    return np.array([2.0 * (value >> bit & 1) - 1 for bit in range(size - 1, -1, -1)])


def _tones(bank: Bank) -> tuple[Symbols, float]:
    """The tones as symbols, and the deviation of the radio carrier under them."""
    step, on = bank.frequency(MPT.rate, MPT.half_hz)
    turns = np.arange(step.size) * (1500 / MPT.rate) % 1.0
    mixed = step * np.exp(-2j * np.pi * turns).astype(np.complex64)
    taps = signal.firwin(81, 1100, fs=MPT.rate).astype(np.float32)
    mixed = signal.oaconvolve(mixed, taps, mode="same")
    inner = np.angle(mixed[1:] * np.conj(mixed[:-1])) * (MPT.rate / (2 * np.pi))
    level = float(2 * np.median(np.abs(mixed))) if mixed.size else 0.0
    return Symbols(MPT, inner, on[1:]), level


def _mpt_passes(word: int) -> bool:
    rest = word >> 16
    checks = 0
    for bit in range(47, -1, -1):
        turn = (rest >> bit ^ checks >> 14) & 1
        checks = checks << 1 & 0x7FFF ^ 0x6815 * turn
    checks ^= 1
    return word >> 1 & 0x7FFF == checks and word.bit_count() % 2 == 0


def _mpt1327(bank: Bank) -> tuple[Evidence, ...] | None:
    symbols, deviation = _tones(bank)
    # Upside down it is the sync word of traffic channels. Up and down are not in doubt here, because
    # turning the radio signal over does not change the tones; a 1 is always the lower one.
    syncs = symbols.hits(_signs(MPT_SYNC, 16), 0.8)
    # On a traffic channel only the sync is inverted. Signalling can be
    # intermittent, so insist on three separate checked words, never sync alone.
    passed = 0
    until = 0.0
    for hit in syncs:
        if hit.inner <= 0 or hit.at < until:
            continue
        levels = symbols.read(hit, 16, 64)
        if levels is not None and _mpt_passes(int.from_bytes(np.packbits(levels < 0), "big")):
            passed += 1
            until = hit.at + 79 * symbols.sps
    if passed >= 3:
        return _named("mpt1327", passed, 3, 1200, deviation)
    hits = [hit for hit in syncs if hit.inner < 0]
    hits = evenly(hits, 128 * symbols.sps, 1.5 * symbols.sps)
    if len(hits) < 3:
        return None
    passed = 0
    for hit in hits:
        for first in (16, -48):  # the message after the sync word, and the word that ends in it
            levels = symbols.read(hit, first, 64)
            if levels is not None:
                word = int("".join("1" if level > 0 else "0" for level in levels), 2)
                passed += _mpt_passes(word)
    if passed >= 3:
        return _named("mpt1327", passed, 3, 1200, deviation)
    return _named("mpt1327", len(hits), 3, 1200, deviation, decoded=False)


# ---------------------------------------------------------------- EDACS and SmartNet

EDACS = (
    Waveform(9600, 5, 8000, low_pass(8400), (1500, 4500)),
    Waveform(4800, 5, 5000, low_pass(4200), (700, 2600)),
)
EDACS_SYNC = 0x555557125555


def _edacs_passes(word: int) -> bool:
    for bit in range(39, 11, -1):
        if word >> bit & 1:
            word ^= 0x1539 << (bit - 12)
    return word == 0


def _edacs(bank: Bank) -> tuple[Evidence, ...] | None:
    for wave in EDACS:
        if wave.rate / 2 > bank.rate:
            continue
        symbols = bank.symbols(wave)
        hits = evenly(symbols.hits(_signs(EDACS_SYNC, 48), 0.8), 288 * symbols.sps, symbols.sps)
        if len(hits) < 3:
            continue
        passed = tried = 0
        for hit in hits:
            levels = symbols.read(hit, 48, 240)
            if levels is None:
                continue
            # three copies, the middle one upside down
            copies = np.clip(levels, -1.5, 1.5).reshape(2, 3, 40)
            words = number(copies[:, 0] - copies[:, 1] + copies[:, 2] > 0)
            tried += 2
            passed += sum(_edacs_passes(int(word)) for word in words if word)
        # Only 12 check bits, so ask for several words and a good share of them. The sync word is not
        # evidence without them: it is nearly all 1010..., which many signals send.
        if passed >= max(4, 0.25 * tried):
            return _named("edacs", passed, 4, wave.baud, _spacing(hits))
    return None


SMARTNET = Waveform(3600, 5, 5000, low_pass(3400), (1200, 3600))


def _smartnet_passes(bits: np.ndarray) -> bool:
    raw = bits.reshape(4, 19).T.ravel()
    data, parity = raw[::2].copy(), raw[1::2]
    wrong = parity ^ data ^ np.append(0, data[:-1])
    # a wrong data bit upsets its own parity bit and the next one
    data[:-1] ^= wrong[:-1] & wrong[1:]
    value, step = 0x0393, 0x036E
    for bit in data[:27].tolist():
        step = step >> 1 ^ 0x0225 if step & 1 else step >> 1
        value ^= step * bit
    return value == number(1 - data[27:37])


def _smartnet(bank: Bank) -> tuple[Evidence, ...] | None:
    symbols = bank.symbols(SMARTNET)
    hits = symbols.fold(_signs(0xAC, 8), 84)
    if len(hits) < 6:
        return None
    passed = 0
    for hit in hits:
        levels = symbols.read(hit, 8, 76)
        if levels is not None:
            passed += _smartnet_passes((levels > 0).astype(np.int64))
    # Ten check bits are few: noise passes one frame in 1,000. A third of the frames is far beyond that.
    if passed < max(4, 0.3 * len(hits)):
        return None
    return _named("smartnet", passed, 4, 3600, _spacing(hits))


READERS = (_dmr_tier3, _p25_control, _edacs, _smartnet, _mpt1327)


FACTS = {
    "symbol_rate": Fact("Bd", 1000, 10_000),
    "deviation": Fact("Hz", 100, 6000),
}


class Trunking:
    """Signalling only. A call on a trunked system is named by the voice detector."""

    name = "trunking"
    version = 2
    scope = "channel"
    types = ("dmr-tier3", "p25-control", "mpt1327", "edacs", "smartnet")
    needs = ()
    facts = FACTS

    def wants(self, candidate: Candidate) -> bool:
        return wants_narrow(candidate)

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        bank = Bank(subject)
        if bank.iq.size < 0.2 * bank.rate:
            return ()
        for reader in READERS:
            found = reader(bank)
            if found:
                return found
        return ()


DETECTORS = (Trunking(),)
