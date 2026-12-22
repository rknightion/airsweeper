"""Long-range surveillance radar and analogue wireless microphones.

Sources: ITU-R M.1463 table 1, system 2 (88.8 us pulses with a 770 kHz chirp, about 300 a second,
1.4 degree beam) and system 1 (5 turns a minute), and makers' data for microphones (Shure and TOA:
32.768 kHz pilot, peak deviation 40 to 48 kHz, 2:1 compander). ETSI EN 300 422 gives the 200 kHz
channel.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from scipy import signal

from airsweeper.synth.base import IQ, Generator, fm, speech

RADAR_RATE = 2_000_000.0
PULSE_S = 88.8e-6
CHIRP_HZ = 770_000.0
INTERVALS_S = (3.05e-3, 3.43e-3, 3.2e-3, 3.6e-3)  # staggered; 301 a second on average
TURN_S = 12.0
BEAM = 1.4 / 360.0


def _pulses(seconds: float, intervals: tuple[float, ...]) -> IQ:
    """Pulses as one receiver hears them: strong while the beam passes, 25 dB weaker from the side."""
    out = np.zeros(round(seconds * RADAR_RATE), np.complex64)
    t = np.arange(round(PULSE_S * RADAR_RATE)) / RADAR_RATE
    pulse = np.exp(1j * np.pi * CHIRP_HZ / PULSE_S * (t - PULSE_S / 2) ** 2).astype(np.complex64)
    at, index = 0.001, 0
    while at < seconds:
        turn = ((at - 0.4 * min(seconds, 1.0)) / TURN_S + 0.5) % 1.0 - 0.5
        gain = max(10 ** (-25 / 20), float(np.exp(-0.5 * np.log(2) * (2 * turn / BEAM) ** 2)))
        start = round(at * RADAR_RATE)
        part = pulse[: out.size - start]
        out[start : start + part.size] = part * np.float32(gain)
        at += intervals[index % len(intervals)]
        index += 1
    return out


def radar(rng: np.random.Generator, seconds: float) -> IQ:
    return _pulses(seconds, INTERVALS_S)


def radar_steady(rng: np.random.Generator, seconds: float) -> IQ:
    return _pulses(seconds, (1 / 380.0,))


AUDIO_RATE = 96_000.0
MICROPHONE_RATE = 384_000.0
PILOT_HZ = 32_768.0


def _compressed(audio: NDArray[np.float64]) -> NDArray[np.float64]:
    """2:1 in decibels, following the level over about 10 ms."""
    size = round(0.01 * AUDIO_RATE)
    level = np.sqrt(np.convolve(audio**2, np.ones(size) / size, mode="same") + 1e-5)
    return audio / np.sqrt(level)


def _microphone(rng: np.random.Generator, seconds: float, pilot: bool) -> IQ:
    count = int(np.ceil(seconds * AUDIO_RATE)) + 10
    hiss = np.convolve(rng.standard_normal(count), [0.5, 0.5], mode="same")
    audio = _compressed(speech(rng, count, AUDIO_RATE) + 0.003 * hiss)
    audio = signal.lfilter([5.8, -4.8], [1], audio)  # 50 us pre-emphasis
    sos = signal.butter(6, [60, 15_000], "bandpass", fs=AUDIO_RATE, output="sos")
    audio = signal.sosfilt(sos, audio)
    audio = np.tanh(audio / (2.5 * audio.std()))
    audio = signal.resample_poly(audio, 4, 1)[: round(seconds * MICROPHONE_RATE)]
    freq = 40_000.0 * audio
    if pilot:
        t = np.arange(freq.size) / MICROPHONE_RATE
        freq = freq + 2_500.0 * np.sin(2 * np.pi * PILOT_HZ * t)
    return fm(freq, MICROPHONE_RATE)


def microphone(rng: np.random.Generator, seconds: float) -> IQ:
    return _microphone(rng, seconds, pilot=True)


def microphone_plain(rng: np.random.Generator, seconds: float) -> IQ:
    return _microphone(rng, seconds, pilot=False)


UHF = (606_500_000, 613_500_000)

GENERATORS = (
    Generator("radar-l", RADAR_RATE, 800_000.0, (1_215_600_000, 1_399_400_000), radar),
    Generator("radio-mic", MICROPHONE_RATE, 75_000.0, UHF, microphone),
)

# Other forms of the same types, for the tests.
RADAR_STEADY = Generator(
    "radar-l", RADAR_RATE, 800_000.0, (1_215_600_000, 1_399_400_000), radar_steady
)
MICROPHONE_PLAIN = Generator("radio-mic", MICROPHONE_RATE, 75_000.0, UHF, microphone_plain)
