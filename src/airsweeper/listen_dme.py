"""ICAO Annex 10, volume I, 3.5.4. Pulse spacing alone gives no range or identity."""

from collections.abc import Iterator

import numpy as np
from scipy import fft

from airsweeper.detectors.aviation import Dme

NAME = "dme"
VERSION = 1
MODES = (NAME,)


def read(iq: np.ndarray, rate: int, mode: str) -> Iterator[tuple[float, None, dict]]:
    """Measure a centred wide channel in independent quarter-second intervals."""
    detector = Dme()
    if mode not in MODES or rate < detector.RATE or rate % 4:
        raise ValueError("DME needs a centred channel at a multiple of four Hz, at least 2 MHz")
    size = round(detector.CHUNK * rate)
    for start in range(0, len(iq) - size + 1, size):
        spectrum = fft.fft(iq[start : start + size], workers=1)
        pulses = detector._pulses(spectrum, 0, rate)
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
