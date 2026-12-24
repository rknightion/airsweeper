"""ICAO Annex 10, volume I, 3.5.4. Pulse spacing alone gives no range or identity."""

from collections.abc import Iterator

import numpy as np
from scipy import fft, ndimage

from airsweeper.detectors.amateur import MORSE
from airsweeper.detectors.aviation import Dme, _groups

NAME = "dme"
VERSION = 2
MODES = (NAME,)
HISTORY_SECONDS = 90


class History:
    """Keep 10 ms coherent pair counts, never wideband IQ, across bank windows."""

    def __init__(self) -> None:
        self.level = np.empty(0)
        self.stop = 0

    def identify(self, start: int, times: np.ndarray) -> tuple[str, float, float] | None:
        # ICAO Annex 10 I, DME identification. A keyed train of 1,350 reply pairs/s
        # adds coherently. Random replies add with unrelated phases.
        gaps = np.diff(times) * 1e6
        first = times[:-1][(abs(gaps - 12) < 1) | (abs(gaps - 30) < 1)]
        bins = (first * 100).astype(int).clip(0, 24)
        phase = np.exp(2j * np.pi * 1350 * first)
        strength = np.hypot(
            np.bincount(bins, weights=phase.real, minlength=25),
            np.bincount(bins, weights=phase.imag, minlength=25),
        )
        if start > self.stop:
            self.level = np.empty(0)
        overlap = max(0, self.stop - start)
        if overlap >= len(strength):
            return None
        self.stop = start + len(strength)
        added = len(strength) - overlap
        self.level = np.concatenate((self.level, strength[overlap:]))[-100 * HISTORY_SECONDS :]
        # Only try a group once, after 0.96 s of silence. The three extra
        # ticks allow the symmetric smoothing filter to settle.
        if len(self.level) < 500 or self.level[-103 - added : -96].max() < 6:
            return None
        smooth = ndimage.uniform_filter1d(self.level, 7)
        keyed = np.where(smooth >= max(6, np.median(self.level) + 3), smooth, 0)
        marks = np.flatnonzero(keyed)
        if not len(marks) or not 99 <= len(keyed) - marks[-1] < 99 + added:
            return None
        groups = list(_groups(keyed))
        if len(groups) < 2:
            return None
        when, code = groups[-1]
        # The last keyed run must belong to this group. A later isolated
        # pulse or a malformed group must not reconfirm an earlier one.
        start_tick = round(when * 100)
        if len(keyed) / 100 - when > 11 or np.any(np.diff(marks[marks >= start_tick]) > 96):
            return None
        for earlier, previous in reversed(groups[:-1]):
            period = when - earlier
            if previous == code and 4 <= period <= 40.5:
                return (
                    "".join(MORSE[c] for c in code),
                    float(period),
                    float(len(keyed) / 100 - when),
                )
        return None


def read(
    iq: np.ndarray, rate: int, mode: str, *, history: History | None = None, origin: float = 0
) -> Iterator[tuple[float, None, dict]]:
    """Measure a centred wide channel in independent quarter-second intervals."""
    history = history or History()
    detector = Dme()
    if mode not in MODES or rate < detector.RATE or rate % 4:
        raise ValueError("DME needs a centred channel at a multiple of four Hz, at least 2 MHz")
    size = round(detector.CHUNK * rate)
    for start in range(0, len(iq) - size + 1, size):
        spectrum = fft.fft(iq[start : start + size], workers=1)
        pulses = detector._pulses(spectrum, 0, rate)
        result_id = history.identify(round(100 * (origin + start / rate)), pulses.times)
        if result_id:
            letters, period, age = result_id
            # Stamp the confirmation in this window. The onset may be in a
            # previous minute, whose checkpoint has already been written.
            yield (
                start / rate + 0.24,
                None,
                {
                    "decoder": NAME,
                    "decoder_version": VERSION,
                    "type": "Morse identification",
                    "modulation": "pulse",
                    "certainty": "measured",
                    "duration_s": 0.01,
                    "text": letters,
                    "parties": [{"scheme": "nav-ident", "value": letters, "role": "sender"}],
                    "measurements": [
                        {"name": "cadence", "unit": "Hz", "value": 1350},
                        {"name": "period", "unit": "s", "value": period},
                        {"name": "seconds_since_onset", "unit": "s", "value": age - 0.01},
                    ],
                },
            )
        if pulses.noise <= 0:
            continue
        result = detector.measure([pulses])
        if result is None:
            continue
        facts, snr, duty, _ = result
        yield (
            start / rate,
            None,
            {
                "decoder": NAME,
                "decoder_version": VERSION,
                "certainty": "measured",
                "duration_s": detector.CHUNK,
                "type": "pulse pairs",
                "variant": facts["mode"],
                "modulation": "pulse",
                "snr_db": float(10 * np.log10(snr)),
                "measurements": [
                    {"name": "spacing", "value": facts["spacing"], "unit": "us"},
                    {"name": "pair_rate", "value": facts["pairs"], "unit": "1/s"},
                    {"name": "filtered_pulse_width", "value": pulses.length * 1e6, "unit": "us"},
                    {"name": "duty", "value": duty * 100, "unit": "%"},
                ],
            },
        )
