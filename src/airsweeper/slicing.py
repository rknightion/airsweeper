"""Plan and audit full-duration slices, independent of the signal classifier.

All frequencies and widths are in Hz. The caller supplies any wider estimates
(e.g. a decoder's entire input window) alongside the observed bandwidth.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Band:
    low: float
    high: float

    def __post_init__(self) -> None:
        if not (math.isfinite(self.low) and math.isfinite(self.high) and self.low < self.high):
            raise ValueError("invalid frequency interval")

    def contains(self, other: Band) -> bool:
        return self.low <= other.low and self.high >= other.high

    def guarded(self, margin: float) -> Band:
        if not math.isfinite(margin) or margin <= 0:
            raise ValueError("expected a positive guard on both sides")
        return Band(self.low - margin, self.high + margin)

    def intersect(self, other: Band) -> Band:
        return Band(max(self.low, other.low), min(self.high, other.high))


def required_band(
    centre: float,
    widths: Iterable[float],
    *,
    minimum_width: float = 12500,
    minimum_guard: float = 3000,
    drift_ppm: float = 5,
    guard_fraction: float = 0.15,
) -> Band:
    """Retain the largest estimate, allowing for drift and modulation skirts."""
    values = (minimum_width, *widths)
    for value in (*values, minimum_guard, drift_ppm, guard_fraction):
        if not math.isfinite(value) or value < 0:
            raise ValueError("invalid bandwidth or margin")
    width = max(values)
    margin = max(minimum_guard, abs(centre) * drift_ppm / 1e6, width * guard_fraction)
    return Band(centre - width / 2, centre + width / 2).guarded(margin)


@dataclass(frozen=True)
class Slice:
    flat: Band
    step: int
    samples: int

    def covers(self, needed: Band, source_samples: int) -> bool:
        """Require one continuous flat passband and every sample on its output grid."""
        return (
            self.step > 0
            and source_samples > 0
            and self.samples == (source_samples + self.step - 1) // self.step
            and self.flat.contains(needed)
        )


def slice_centre(needed: Band, flat_width: float, grid: float) -> float | None:
    """Centre on an FFT bin, or request a wider cut if rounding costs a margin."""
    if not (math.isfinite(grid) and grid > 0 and math.isfinite(flat_width) and flat_width > 0):
        raise ValueError("invalid FFT grid or flat width")
    centre = round((needed.low + needed.high) / (2 * grid)) * grid
    flat = Band(centre - flat_width / 2, centre + flat_width / 2)
    return centre if flat.contains(needed) else None


def continuous(spans: Iterable[tuple[int, int]], samples: int) -> bool:
    """Check sample coverage using half-open spans. Overlap cannot mask a gap."""
    end = 0
    for start, stop in sorted(spans):
        if start < 0 or start > end or stop <= start or stop > samples:
            return False
        end = max(end, stop)
    return samples > 0 and end == samples
