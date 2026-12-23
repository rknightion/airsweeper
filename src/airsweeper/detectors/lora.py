"""LoRa chirp spread spectrum, and the networks that run on it: Meshtastic, MeshCore and LoRaWAN.

A packet starts with equal up-chirps that each sweep the whole bandwidth in 2^factor / bandwidth seconds, then two
up-chirps shifted by eight times each half of the sync word, then two and a quarter down-chirps (Semtech SX1276 data
sheet and AN1200.22; the shifts are described by Xu et al., 2022, "From Demodulation to Decoding"). The Meshtastic sync
word and its pairs of bandwidth and factor are those of the Meshtastic firmware (RadioLibInterface.h, MeshRadio.h).

MeshCore uses the sync word of any private network, so only its settings tell it apart: those that its firmware
is built with (platformio.ini, CustomSX1262.h), which are also its preset for Europe and the UK. LoRaWAN: sync word, bandwidth
and European channels from the LoRa Alliance's RP002-1.0.3, and the five more channels that The Things Network adds.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact, FactValue, score_db

BANDWIDTHS = (500_000, 250_000, 125_000, 62_500)  # widest first
FACTORS = range(5, 13)
CHIRPS = 6
SHARE = 0.3  # of the power of a window that must land on one line once the chirp is taken out
BURSTS = 6
LOOK_SYMBOLS = 40  # longer than any usual preamble with its sync symbols
MESHTASTIC_SYNC = 0x2B
MESHTASTIC_PRESETS = {
    (500_000, 7),
    (500_000, 11),
    (250_000, 7),
    (250_000, 8),
    (250_000, 9),
    (250_000, 10),
    (250_000, 11),
    (125_000, 11),
    (125_000, 12),
}
MESHCORE = (869_618_000, 62_500, 8, 0x12)  # channel, bandwidth, factor, sync word
LORAWAN_SYNC = 0x34
LORAWAN_HZ = (
    *(868_100_000, 868_300_000, 868_500_000, 869_525_000),
    *(867_100_000, 867_300_000, 867_500_000, 867_700_000, 867_900_000),
)
OFF_HZ = 15_000  # what two cheap crystals and a rough centre may add up to


@dataclass(frozen=True, slots=True)
class _Preamble:
    bandwidth_hz: int
    factor: int
    share: float
    sync: int | None


def _lines(
    iq: NDArray[np.complex64], chirp: NDArray[np.complex64]
) -> tuple[NDArray[np.int64], NDArray[np.float64]]:
    """For each window: the strongest line after taking the chirp out, in half bins, and its share of the power."""
    size = chirp.size
    windows = iq[: iq.size // size * size].reshape(-1, size)
    power = np.abs(fft.fft(windows * chirp, 2 * size, axis=1)) ** 2
    best = np.argmax(power, axis=1)
    total = size * np.sum(np.abs(windows) ** 2, axis=1) + 1e-30
    return best, power[np.arange(best.size), best] / total


def _apart(first: NDArray[np.int64] | int, second: NDArray[np.int64] | int, around: int) -> NDArray:
    """Signed distance on a circle."""
    return (np.asarray(first) - second + around // 2) % around - around // 2


def _longest_run(good: NDArray[np.bool_]) -> tuple[int, int]:
    edges = np.flatnonzero(np.diff(np.concatenate([[0], good.view(np.int8), [0]]))).reshape(-1, 2)
    if not edges.size:
        return 0, 0
    start, stop = edges[np.argmax(edges[:, 1] - edges[:, 0])]
    return int(start), int(stop)


def _preamble(chips: NDArray[np.complex64], bandwidth_hz: int, factor: int) -> _Preamble | None:
    """Look for a whole preamble in samples taken at one a chip."""
    size = 1 << factor
    n = np.arange(size) + 0.5
    up = np.exp(1j * np.pi * (n * n / size - n)).astype(np.complex64)
    line, share = _lines(chips, np.conj(up))
    if line.size < CHIRPS + 2:
        return None
    same = (share[1:] > SHARE) & (share[:-1] > SHARE)
    same &= np.abs(_apart(line[1:], line[:-1], 2 * size)) <= 2
    first, last = _longest_run(same)
    if last - first < CHIRPS - 1:
        return None
    strength = float(np.median(share[first : last + 1]))
    # Start the windows where the chirps start. A frequency error shifts them by a few percent, which does no harm.
    shift = int(
        -np.median(_apart(line[first : last + 1], int(line[first]), 2 * size)) - line[first]
    )
    start = first * size + (shift // 2) % size
    aligned = chips[start : start + (last - first + 9) * size]
    ups, up_share = _lines(aligned, np.conj(up))
    _, down_share = _lines(aligned, up)
    falling = (down_share > SHARE) & (down_share > 2 * up_share)
    pair = np.flatnonzero(falling[1:] & falling[:-1])
    pair = pair[pair >= CHIRPS]
    if not pair.size:
        return None
    turn = int(pair[0])
    rest = int(np.median(_apart(ups[: turn - 2], int(ups[0]), 2 * size))) + int(ups[0])
    halves = _apart(ups[turn - 2 : turn], rest, 2 * size) % (2 * size) / 16
    nearest = np.rint(halves)
    word = None
    # the shifts of a short chirp go round the circle, so that several words look the same
    if factor >= 7 and np.all(np.abs(halves - nearest) <= 0.15) and np.all(nearest < 16):
        word = int(nearest[0]) << 4 | int(nearest[1])
    return _Preamble(bandwidth_hz, factor, strength, word)


def _network(hz: int, bandwidth_hz: int, factor: int, syncs: set[int]) -> str | None:
    """The network that these settings belong to. Other people may use them too, so this proves nothing."""
    channel, *settings, sync = MESHCORE
    if abs(hz - channel) <= OFF_HZ and [bandwidth_hz, factor] == settings and syncs == {sync}:
        return "meshcore"
    on_channel = any(abs(hz - channel) <= OFF_HZ for channel in LORAWAN_HZ)
    if on_channel and bandwidth_hz == 125_000 and factor >= 7 and syncs == {LORAWAN_SYNC}:
        return "lorawan"
    return None


class LoRa:
    name = "lora"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("lora", "meshtastic", "meshcore", "lorawan")
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "bandwidth": Fact("Hz", 62_500, 500_000),
        "factor": Fact("", 5, 12),
        "sync": Fact(words=frozenset(f"0x{word:02X}" for word in range(256))),
    }

    def wants(self, candidate: Candidate) -> bool:
        # the shortest preamble of all lasts 2 ms, and its packet several times that
        return 40_000 <= candidate.width_hz <= 750_000 and candidate.longest_s >= 0.004

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        found = self._search(subject)
        if not found:
            return
        # A chirp of twice the bandwidth and four times the length has the same slope, so half of it passes for the
        # narrower one. The widest that explains the signal about as well as any is the right one.
        enough = 0.8 * max(f.share for f in found)
        best = max((f for f in found if f.share >= enough), key=lambda f: (f.bandwidth_hz, f.share))
        alike = [f for f in found if (f.bandwidth_hz, f.factor) == (best.bandwidth_hz, best.factor)]
        words = [f.sync for f in alike if f.sync is not None]
        mesh = MESHTASTIC_SYNC in words and (best.bandwidth_hz, best.factor) in MESHTASTIC_PRESETS
        facts: dict[str, FactValue] = {
            "bandwidth": best.bandwidth_hz,
            "factor": best.factor,
            "carries": "data",
        }
        if words:
            facts["sync"] = f"0x{max(words, key=words.count):02X}"
        margin = best.share / (1 - min(best.share, 0.99)) / (SHARE / (1 - SHARE))
        yield Evidence(
            "meshtastic" if mesh else "lora",
            Certainty.MEASURED,
            score_db(10 * float(np.log10(margin))),
            facts,
        )
        hz = subject.candidate.centre_hz
        network = _network(hz, best.bandwidth_hz, best.factor, set(words))
        if network and not mesh:
            yield Evidence(network, Certainty.LIKELY, 0.0, facts)

    def _search(self, subject: Channel) -> list[_Preamble]:
        width = subject.candidate.width_hz
        starts = _starts(subject)
        found: list[_Preamble] = []
        for bandwidth in BANDWIDTHS:
            if not 0.7 * width <= bandwidth <= min(2.3 * width, subject.rate_hz):
                continue
            iq, step = subject.iq, subject.rate_hz // bandwidth
            if subject.rate_hz % bandwidth:
                step = max(2, step)
                iq = subject.resampled(bandwidth * step)
            scale = iq.size / max(1, subject.iq.size)
            for start in starts:
                for factor in FACTORS:
                    size = 1 << factor
                    begin = max(0, round(start * scale) - 2 * size * step)
                    # one sample a chip folds the chirp onto itself, which is what makes it a single line
                    chips = iq[begin : begin + LOOK_SYMBOLS * size * step : step]
                    for part in (
                        chips,
                        np.conj(chips),
                    ):  # gateways send with the spectrum turned over
                        if hit := _preamble(part, bandwidth, factor):
                            found.append(hit)
                if len(found) >= 3:
                    break
        return found


def _starts(subject: Channel) -> list[int]:
    """Where the longest bursts start, as positions in the samples."""
    out: list[int] = []
    spans = sorted(subject.candidate.spans, key=lambda s: s.seconds, reverse=True)
    for span in spans[: 4 * BURSTS]:
        for piece, time in zip(subject.pieces, subject.times, strict=True):
            if time.start <= span.start < time.stop:
                out.append(piece.start + round((span.start - time.start) * subject.rate_hz))
                break
        if len(out) == BURSTS:
            break
    return out or [0]


DETECTORS = (LoRa(),)
