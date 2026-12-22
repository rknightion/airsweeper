"""TETRA base stations and radios, from ETSI EN 300 392-2 V3.8.1.

Both directions are pi/4-DQPSK at 18,000 symbols a second (clause 5). They are measured by the training sequences of
clause 9.4.4.3, which come back at the slot length of 255 symbols. A base station is decoded when the block in its
synchronisation bursts passes its checksum (clause 8.3.1.2). That block is sent in clear and names the network. Nothing
in it is reported.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact, score_count

SYMBOL_RATE = 18_000
SPS = 4
RATE = SYMBOL_RATE * SPS
SLOT = 255 * SPS
LOOK_S = 6.0  # holds five synchronisation bursts, which come about once in 1.02 s
LINE_DB = 6.0
HIT = 0.85  # one symbol of the 11 in a normal training sequence may be wrong
FOLD = 0.5
FOLD_SLOTS = 20
UP_HITS = 4
BLOCK_TRIALS = 40
BLOCKS_NEEDED = 2

NORMAL_1 = "1101000011101001110100"
NORMAL_2 = "0111101001000011011110"
NORMAL_3 = "1011011100000110101101"
EXTENDED = "100111010000111010011101000011"
SYNC = "11000001100111001110100111000001100111"

type Complex = NDArray[np.complex64]


def _pattern(bits: str) -> Complex:
    """The conjugate of the phase changes for a training sequence (table 5.1)."""
    turn = {"00": 1, "01": 3, "10": -1, "11": -3}
    steps = np.array([turn[bits[i : i + 2]] for i in range(0, len(bits), 2)])
    return np.exp(-0.25j * np.pi * steps).astype(np.complex64)


PATTERNS = {
    name: _pattern(bits)
    for name, bits in (
        ("n", NORMAL_1),
        ("p", NORMAL_2),
        ("q", NORMAL_3),
        ("x", EXTENDED),
        ("y", SYNC),
    )
}


def _rrc(alpha: float = 0.35, span: int = 5) -> NDArray[np.float32]:
    """Root raised cosine from its spectrum (clause 5.5), which avoids the gaps in the time formula."""
    size = 2 * span * SPS + 1
    f = np.abs(np.fft.fftfreq(1024, 1 / SPS))
    edge = np.clip((2 * f - 1 + alpha) / (2 * alpha), 0, 1)
    taps = np.fft.fftshift(np.fft.ifft(np.cos(0.5 * np.pi * edge)).real)
    middle = taps[512 - size // 2 : 512 + size // 2 + 1] * np.hanning(size + 2)[1:-1]
    return (middle / middle.sum()).astype(np.float32)


def _changes(iq: Complex, rate_hz: float) -> Complex:
    """Direction of the phase change over one symbol, at four samples a symbol."""
    turn = np.angle(np.vdot(iq[:-1], iq[1:]))
    iq = iq * np.exp(-1j * turn * np.arange(iq.size)).astype(np.complex64)
    whole = int(np.gcd(round(rate_hz), RATE))
    iq = signal.resample_poly(iq, RATE // whole, round(rate_hz) // whole)
    iq = signal.oaconvolve(iq, _rrc(), mode="same").astype(np.complex64)
    step = iq[SPS:] * np.conj(iq[:-SPS])
    return step / np.maximum(np.abs(step), 1e-20)


def _match(step: Complex, pattern: Complex) -> Complex:
    """1 in size where the pattern starts. Its angle is what a frequency error adds to each symbol."""
    count = step.size - SPS * (pattern.size - 1)
    out = np.zeros(max(0, count), np.complex64)
    for k, turn in enumerate(pattern):
        out += step[SPS * k : SPS * k + out.size] * turn
    return out / pattern.size


def _peaks(match: Complex, height: float) -> NDArray[np.intp]:
    return signal.find_peaks(np.abs(match), height=height, distance=3 * SPS)[0]


def _scrambling() -> NDArray[np.float32]:
    """The sequence for the synchronisation block, as signs. The colour code is zero there (8.2.5.2)."""
    register = [1, 1] + [0] * 30
    for k in range(32, 152):
        taps = (1, 2, 4, 5, 7, 8, 10, 11, 12, 16, 22, 23, 26, 32)
        register.append(sum(register[k - t] for t in taps) & 1)
    return 1 - 2 * np.array(register[32:], np.float32)


def _trellis() -> tuple[NDArray[np.intp], NDArray[np.float32], NDArray[np.float32]]:
    """For each state after a bit: the two states before it, and the signs of both kept outputs.

    A state holds the last four bits, newest in the top place.
    """
    before = np.zeros((16, 2), np.intp)
    first = np.zeros((16, 2), np.float32)
    second = np.zeros((16, 2), np.float32)
    for after in range(16):
        bit = after >> 3
        for oldest in range(2):
            state = ((after & 7) << 1) | oldest
            d1, d2, d3, d4 = (state >> 3) & 1, (state >> 2) & 1, (state >> 1) & 1, state & 1
            before[after, oldest] = state
            first[after, oldest] = 1 - 2 * ((bit + d1 + d4) & 1)
            second[after, oldest] = 1 - 2 * ((bit + d2 + d3 + d4) & 1)
    return before, first, second


def _viterbi(soft: NDArray[np.float32]) -> NDArray[np.uint8]:
    """Undo the rate 2/3 code of clause 8.2.3.1 for many blocks at once: 120 soft bits to 80 bits."""
    before, first, second = _trellis()
    blocks = soft.shape[0]
    metric = np.full((blocks, 16), -1e9, np.float32)
    metric[:, 0] = 0
    choices = np.zeros((80, blocks, 16), np.uint8)
    at = 0
    for k in range(80):
        gain = soft[:, at, None, None] * first
        at += 1
        if k % 2 == 0:
            gain = gain + soft[:, at, None, None] * second
            at += 1
        both = metric[:, before] + gain
        choices[k] = np.argmax(both, axis=2)
        metric = both.max(axis=2)
    out = np.zeros((blocks, 80), np.uint8)
    state = np.zeros(blocks, np.intp)  # the tail bits bring the encoder back to zero
    rows = np.arange(blocks)
    for k in range(79, -1, -1):
        out[:, k] = state >> 3
        state = before[state, choices[k, rows, state]]
    return out


def _checks(bits: NDArray[np.uint8]) -> bool:
    """The 16-bit checksum of clause 8.2.3.3 over 60 bits, and a system code for trunked TETRA."""
    value = 0xFFFF
    for bit in bits[:76].tolist():
        top = (value >> 15) ^ bit
        value = (value << 1) & 0xFFFF
        if top:
            value ^= 0x1021
    return value == 0x1D0F and bits[0] == 0


def _good_blocks(step: Complex, match: Complex) -> int:
    """How many synchronisation bursts hold a block with a good checksum."""
    places = _peaks(match, 0.75)
    places = places[places >= 60 * SPS]
    places = places[np.argsort(-np.abs(match[places]))][:BLOCK_TRIALS]
    if not places.size:
        return 0
    symbols = step[places[:, None] - 60 * SPS + SPS * np.arange(60)]
    symbols = symbols * np.exp(-1j * np.angle(match[places]))[:, None]
    soft = np.stack([symbols.imag, symbols.real], axis=2).reshape(-1, 120).astype(np.float32)
    soft = (soft * _scrambling())[:, (11 * np.arange(1, 121)) % 120]
    return sum(_checks(row) for row in _viterbi(soft))


class Tetra:
    name = "tetra"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("tetra-down", "tetra-up")
    needs: tuple[str, ...] = ()
    facts = {  # noqa: RUF012 - the interface asks for a plain attribute
        "bursts": Fact("bursts", 1, 10_000),
        "slots": Fact("slots", 1, 4),
    }

    def wants(self, candidate: Candidate) -> bool:
        return 13_000 <= candidate.width_hz <= 40_000 and candidate.on_air_s >= 0.05

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        if subject.rate_hz < 2.2 * SYMBOL_RATE:
            return
        if subject.line("envelope", SYMBOL_RATE, 30) < LINE_DB:
            return
        piece = max(subject.pieces, key=lambda p: p.stop - p.start)
        iq = subject.iq[piece][: round(LOOK_S * subject.rate_hz)]
        if iq.size < 0.1 * subject.rate_hz:
            return
        step = _changes(iq, subject.rate_hz)
        found = self._down(step) or self._up(step, subject, piece)
        if found:
            yield found

    def _down(self, step: Complex) -> Evidence | None:
        """A base station sends the third normal sequence across every slot boundary."""
        match = _match(step, PATTERNS["q"])
        slots = match.size // SLOT
        if slots < FOLD_SLOTS:
            return None
        rows = match[: slots * SLOT].reshape(slots, SLOT)
        mean = np.abs(rows.mean(axis=0))
        place = int(np.argmax(mean))
        if mean[place] < FOLD:
            return None
        bursts = int(np.sum(np.abs(rows[:, place]) > 0.7))
        blocks = _good_blocks(step, _match(step, PATTERNS["y"]))
        # 40 tries at a 16-bit checksum give two false passes in under one recording in a million
        sure = Certainty.DECODED if blocks >= BLOCKS_NEEDED else Certainty.MEASURED
        return Evidence("tetra-down", sure, score_count(bursts, FOLD_SLOTS), {"bursts": bursts})

    def _up(self, step: Complex, subject: Channel, piece: slice) -> Evidence | None:
        """Radios send one training sequence in the middle of each burst, on a shared slot clock."""
        starts, angles = [], []
        # symbols from the start of the slot to the sequence; a control burst fits in either half
        for name, delays in (("n", (127,)), ("p", (127,)), ("x", (59, 186.5))):
            match = _match(step, PATTERNS[name])
            places = _peaks(match, HIT)
            for delay in delays:
                starts.append(places - delay * SPS)
                angles.append(np.angle(match[places]))
        start, angle = np.concatenate(starts), np.concatenate(angles)
        if start.size < UP_HITS:
            return None
        apart = (start[:, None] - start + SLOT / 2) % SLOT - SLOT / 2
        turned = np.abs(np.angle(np.exp(1j * (angle[:, None] - angle))))
        near = (np.abs(apart) <= 1.5 * SPS) & (turned < 0.6)
        best = int(np.argmax(near.sum(axis=1)))
        numbers = np.unique(np.round((start[near[best]] - start[best]) / SLOT).astype(int))
        on_air = float(np.mean(subject.active[piece][: round(LOOK_S * subject.rate_hz)]))
        needed = max(UP_HITS, round(0.3 * on_air * step.size / SLOT))
        if numbers.size < needed:
            return None
        used = np.bincount(numbers % 4, minlength=4)
        return Evidence(
            "tetra-up",
            Certainty.MEASURED,
            score_count(numbers.size, UP_HITS),
            {"bursts": int(numbers.size), "slots": int(np.sum(used >= max(1, 0.1 * used.max())))},
        )


DETECTORS = (Tetra(),)
