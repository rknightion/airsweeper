"""A radio that does not exist: noise plus a small invented world of signals. Used by the demo and by tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from airsweeper.sources.base import Capture, RadioInfo
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, gfsk, random_bits
from airsweeper.synth.scene import Placement, mix

RATE = 2_400_000
FULL = 32_767


def _mystery(rng: np.random.Generator, seconds: float) -> IQ:
    """A made-up system that no detector knows, so that the demo has something unknown to show."""
    rate = 48_000
    out = np.zeros(round(seconds * rate), np.complex64)
    for at in np.arange(0.2, seconds - 0.3, 0.75):
        burst = gfsk(random_bits(rng, 370), 30, rate, 5200, 0.7)[: round(0.23 * rate)]
        first = round(at * rate)
        out[first : first + burst.size] = burst[: out.size - first]
    return out


MYSTERY = Generator("mystery", 48_000, 14_000, (0, 0), _mystery)

# (type, frequency in Hz, signal-to-noise ratio in dB). The frequencies are ones that the standards or common
# international use give to each type; nothing here was heard anywhere.
WORLD: tuple[tuple[str, int, float], ...] = (
    ("wfm", 97_500_000, 35), ("rds", 98_300_000, 38), ("comb-steady", 98_900_000, 22),
    ("vor", 113_000_000, 25), ("ils", 109_900_000, 25), ("carrier", 113_600_000, 20),
    ("am-voice", 130_500_000, 22), ("am-voice", 131_200_000, 16), ("acars", 131_725_000, 25),
    ("vdl2", 136_975_000, 22), ("am-voice", 136_200_000, 20),
    ("aprs", 144_800_000, 25), ("ssb-voice", 144_300_000, 22), ("nfm-voice", 145_500_000, 25),
    ("cw", 144_050_000, 20), ("dstar", 145_600_000, 20), ("ysf", 145_350_000, 20),
    ("pocsag", 153_350_000, 25), ("flex", 153_100_000, 22), ("dmr", 153_800_000, 22),
    ("p25-1", 152_700_000, 20), ("nxdn", 152_500_000, 20), ("mystery", 153_600_000, 20),
    ("ais", 161_975_000, 25), ("ais", 162_025_000, 18), ("nfm-voice", 161_650_000, 22),
    ("dab", 223_936_000, 20),
    ("tetra-down", 390_512_500, 25), ("tetra-down", 390_887_500, 18), ("tetra-up", 390_200_000, 20),
    ("rs41", 403_500_000, 20), ("dfm", 402_900_000, 20), ("mystery", 403_100_000, 16),
    ("ook-device", 433_920_000, 25), ("fsk-device", 434_300_000, 22), ("lora", 433_375_000, 15),
    ("sensor-weather", 433_650_000, 25), ("pulses", 433_920_000, 6),
    ("nfm-voice", 446_006_250, 25), ("nfm-voice", 446_081_250, 18), ("dmr", 446_143_750, 22),
    ("dpmr", 446_196_875, 20), ("m17", 446_600_000, 20),
    ("meshtastic", 869_525_000, 15), ("zwave", 868_420_000, 22), ("wmbus", 868_950_000, 20),
    ("sigfox", 868_130_000, 25), ("comb-pulsed", 868_700_000, 12),
    ("gsm", 947_400_000, 25), ("gsm-r", 921_600_000, 22),
    ("ads-b", 1_090_000_000, 20),
    ("inmarsat-c", 1_541_450_000, 18), ("iridium", 1_626_270_833, 20),
)  # fmt: skip


def world() -> list[tuple[Generator, int, float]]:
    known = generators() | {"mystery": MYSTERY}
    return [(known[name], hz, snr) for name, hz, snr in WORLD if name in known]


def demo_ranges() -> tuple[tuple[float, float], ...]:
    """The smallest set of 2 MHz slices, in MHz, that hold every signal of the world."""
    out: list[tuple[float, float]] = []
    group: list[tuple[float, float]] = []
    for generator, hz, _ in sorted(world(), key=lambda item: item[1]):
        half = min(generator.width_hz, 1_900_000) / 2
        edge = (hz - half, hz + half)
        if group and max(edge[1], *(e[1] for e in group)) - group[0][0] > 1_900_000:
            out.append(_around(group))
            group = []
        group.append(edge)
    if group:
        out.append(_around(group))
    return tuple(out)


def _around(group: list[tuple[float, float]]) -> tuple[float, float]:
    middle = (min(e[0] for e in group) + max(e[1] for e in group)) / 2
    # keep clear of the centre, where a real receiver has its own spike
    while any(abs(hz - middle) < 25_000 for _, hz, _ in WORLD):
        middle += 10_000
    return (round((middle - 950_000) / 1e6, 4), round((middle + 950_000) / 1e6, 4))


class Synthetic:
    def describe(self) -> RadioInfo:
        return RadioInfo("synthetic", 24_000_000, 1_766_000_000, (RATE,), 0.83, (0.0,), "ci16_le")

    def capture(
        self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
    ) -> Capture:
        start = datetime.now(UTC)
        half = 0.42 * rate_hz
        placed = [
            Placement(generator, hz, snr)
            for generator, hz, snr in world()
            if abs(hz - centre_hz) < half or generator.width_hz > abs(hz - centre_hz) * 1.9
        ]
        rng = np.random.default_rng(centre_hz % 2**32)
        done = 0
        with path.open("wb") as out:
            while done < round(seconds * rate_hz):  # in pieces, to keep memory small
                length = min(12.0, seconds - done / rate_hz)
                iq = mix(placed, centre_hz, rate_hz, length, rng)
                values = np.clip(np.rint(iq.view(np.float32) * 32_768), -FULL, FULL)
                out.write(values.astype("<i2").tobytes())
                done += iq.size
        return Capture(done, 0, start, seconds)

    def close(self) -> None:
        pass
