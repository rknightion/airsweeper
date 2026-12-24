"""Private Morse groups from VOR and localisers. ICAO Annex 10 volume I, 3.1 and 3.3."""

from collections.abc import Iterator

import numpy as np
from scipy import signal

from airsweeper.detectors.aviation import Vor, identification, localiser_identification

NAME = "nav-ident"
VERSION = 2
MODES = (NAME,)
HISTORY_SECONDS = 60


class History:
    """Reassemble short, overlapping channel windows on a busy bank."""

    def __init__(self) -> None:
        self.iq = np.empty(0, dtype=np.complex64)
        self.stop = 0
        self.last_onset = -1.0

    def append(self, iq: np.ndarray, rate: int, origin: float) -> None:
        start = round(origin * rate)
        if start > self.stop:
            self.iq = np.empty(0, dtype=np.complex64)
            self.last_onset = -1.0
        overlap = max(0, self.stop - start)
        if overlap < len(iq):
            self.stop = start + len(iq)
            fresh = iq[overlap:]
            keep = max(0, rate * HISTORY_SECONDS - len(fresh))
            if keep:
                self.iq = np.concatenate((self.iq[-keep:], fresh))
            else:
                self.iq = fresh[-rate * HISTORY_SECONDS :].copy()


def read(
    iq: np.ndarray, rate: int, mode: str, *, history: History | None = None, origin: float = 0
) -> Iterator[tuple[float, None, dict]]:
    """Measure repeated identifications in one pre-tuned moment. Never use for navigation."""
    if mode not in MODES or rate < 24000 or rate % 100:
        raise ValueError("expected nav-ident at a multiple of 100 Hz, at least 24 kHz")
    if history is not None:
        history.append(iq, rate, origin)
        iq = history.iq
    vor = Vor()
    for start in range(0, len(iq), 60 * rate):
        x = iq[start : start + 60 * rate]
        if len(x) < 12 * rate:
            break
        head = signal.resample_poly(x[: 2 * rate], vor.RATE, rate)
        measured = vor._measure(head)
        metrics = []
        if measured:
            variant = "VOR"
            result = identification(abs(x), rate)
            for field, unit in (("depth_30", "%"), ("depth_9960", "%"), ("swing", "Hz")):
                metrics.append({"name": field, "unit": unit, "value": measured[1][field]})
        else:
            variant = "ILS localiser"
            result = localiser_identification(x, rate)
        if result is None:
            continue
        if result.localiser_depths:
            low, high = result.localiser_depths
            metrics.extend(
                [
                    {"name": "depth_90", "unit": "%", "value": 100 * low},
                    {"name": "depth_150", "unit": "%", "value": 100 * high},
                    {
                        "name": "depth_90_minus_150",
                        "unit": "percentage points",
                        "value": 100 * (low - high),
                    },
                ]
            )
        delay = start / rate + result.times[0]
        if history is not None:
            begin = (history.stop - len(iq)) / rate
            latest = begin + result.times[-1]
            if latest <= history.last_onset + 0.18:
                continue
            history.last_onset = latest
            # Stamp the newly confirmed observation in the current interval.
            # Retain offsets to all onsets, including those in earlier windows.
            delay = max(0.0, latest - origin)
            offsets = [begin + t - origin - delay for t in result.times]
        else:
            offsets = [t - result.times[0] for t in result.times]
        yield (
            delay,
            None,
            {
                "decoder": NAME,
                "decoder_version": VERSION,
                "certainty": "measured",
                "variant": variant,
                "type": "Morse identification",
                "modulation": "AM",
                "text": result.letters,
                "parties": [{"scheme": "nav-ident", "value": result.letters, "role": "sender"}],
                "repeat_offsets_s": offsets,
                "measurements": [
                    *metrics,
                    {"name": "tone", "unit": "Hz", "value": result.tone_hz},
                    {"name": "period", "unit": "s", "value": result.period_s},
                    {"name": "groups", "unit": "groups", "value": len(result.times)},
                ],
            },
        )
