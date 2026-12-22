"""Broadcast FM: stereo multiplex and RDS.

Sources: ITU-R BS.450 (75 kHz peak deviation, 19 kHz pilot at 8 to 10%, 38 kHz difference channel,
pre-emphasis) and IEC 62106 / EN 50067 (57 kHz subcarrier, 1,187.5 bit/s biphase symbols, 26-bit
blocks with offset words).
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from scipy import signal

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, fm, speech

RATE = 480_000.0
AUDIO_RATE = 48_000.0
PEAK_HZ = 75_000.0
PILOT_HZ = 19_000.0
RDS_BITS = 1187.5
RDS_RATE = 38_000.0  # 32 samples a bit
RDS_DEVIATION_HZ = 3_000.0
OFFSETS = (0x0FC, 0x198, 0x168, 0x1B4)  # A, B, C, D
CHECK_POLYNOMIAL = 0x1B9  # x^10 + x^8 + x^7 + x^5 + x^4 + x^3 + 1
PROGRAMME = 0xFACE  # invented programme identification
STATION = "TEST FM1"
RADIOTEXT = "TEST1 RADIOTEXT ON AIRSWEEPER   "


def _programme(rng: np.random.Generator, count: int) -> NDArray[np.float64]:
    """Notes, speech and hiss up to 15 kHz, pre-emphasised, peak 1."""
    t = np.arange(count) / AUDIO_RATE
    step = round(0.25 * AUDIO_RATE)
    notes = 110 * 2 ** (rng.integers(0, 36, (3, count // step + 1)) / 12)
    audio = np.zeros(count)
    for voice in notes:
        phase = 2 * np.pi * np.cumsum(np.repeat(voice, step)[:count]) / AUDIO_RATE
        for harmonic in (1, 2, 3, 5, 8):
            audio += np.sin(harmonic * phase) / harmonic
    decay = np.exp(-(t % 0.25) / 0.15)
    audio = audio * decay + 1.5 * speech(rng, count, AUDIO_RATE) + 0.15 * rng.standard_normal(count)
    tau = 50e-6 * AUDIO_RATE
    audio = signal.lfilter([1 + tau, -tau], [1], audio)
    sos = signal.butter(8, [30, 15_000], "bandpass", fs=AUDIO_RATE, output="sos")
    audio = signal.sosfilt(sos, audio)
    return np.tanh(audio / (1.2 * audio.std() + 1e-9))


def _rds_bits(count: int) -> Bits:
    """Groups 0A (station name) and 2A (radio text) in turn, with their check words."""
    out: list[Bits] = []
    group = 0
    while len(out) * 26 < count:
        segment = group // 2
        if group % 2 == 0:
            at = segment % 4
            blocks = [PROGRAMME, (0 << 12) | (10 << 5) | (1 << 3) | at, 0xE0CD]
            text = STATION[2 * at : 2 * at + 2]
        else:
            at = segment % (len(RADIOTEXT) // 4)
            part = RADIOTEXT[4 * at : 4 * at + 4]
            blocks = [PROGRAMME, (2 << 12) | (10 << 5) | at, ord(part[0]) << 8 | ord(part[1])]
            text = part[2:]
        blocks.append(ord(text[0]) << 8 | ord(text[1]))
        for value, offset in zip(blocks, OFFSETS, strict=True):
            data = bits_of(value, 16)
            check = crc(data, CHECK_POLYNOMIAL, 10) ^ offset
            out.append(np.concatenate([data, bits_of(check, 10)]))
        group += 1
    return np.concatenate(out)[:count]


def _rds(seconds: float) -> NDArray[np.float64]:
    """Differentially coded biphase symbols behind the cosine filter of IEC 62106, peak about 1."""
    bits = _rds_bits(int(seconds * RDS_BITS) + 40)
    coded = np.cumsum(bits) % 2 * 2.0 - 1.0
    sps = round(RDS_RATE / RDS_BITS)
    train = np.zeros(coded.size * sps)
    train[::sps] = coded
    train[sps // 2 :: sps] = -coded
    freqs = np.linspace(0, 2 * RDS_BITS, 40)
    gain = np.cos(np.pi * freqs / (4 * RDS_BITS))
    taps = signal.firwin2(
        257, np.append(freqs, RDS_RATE / 2), np.append(gain, 0.0), fs=RDS_RATE, window="hann"
    )
    shaped = signal.oaconvolve(train, taps, mode="same")
    return signal.resample_poly(shaped / np.abs(shaped).max(), 240, 19)


def _broadcast(rng: np.random.Generator, seconds: float, stereo: bool, rds: bool) -> IQ:
    count = round(seconds * RATE)
    audio_count = int(np.ceil(seconds * AUDIO_RATE)) + 10
    left = _programme(rng, audio_count)
    up = round(RATE / AUDIO_RATE)
    left = signal.resample_poly(left, up, 1)[:count]
    phase = 2 * np.pi * PILOT_HZ * np.arange(count) / RATE
    multiplex = 0.9 * left
    if stereo:
        other = signal.resample_poly(_programme(rng, audio_count), up, 1)[:count]
        right = 0.6 * left + 0.4 * other
        multiplex = 0.45 * ((left + right) + (left - right) * np.sin(2 * phase))
        multiplex += 0.09 * np.sin(phase)
    freq = PEAK_HZ * multiplex
    if rds:
        freq = freq + RDS_DEVIATION_HZ * _rds(seconds + 0.02)[:count] * np.cos(3 * phase)
    return fm(freq, RATE)


def stereo_fm(rng: np.random.Generator, seconds: float) -> IQ:
    return _broadcast(rng, seconds, stereo=True, rds=False)


def mono_fm(rng: np.random.Generator, seconds: float) -> IQ:
    return _broadcast(rng, seconds, stereo=False, rds=False)


def stereo_rds(rng: np.random.Generator, seconds: float) -> IQ:
    return _broadcast(rng, seconds, stereo=True, rds=True)


BAND = (88_000_000, 107_500_000)

GENERATORS = (
    Generator("wfm", RATE, 150_000.0, BAND, stereo_fm),
    Generator(
        "rds",
        RATE,
        150_000.0,
        BAND,
        stereo_rds,
        markers=(STATION, RADIOTEXT.strip(), "TEST1", f"{PROGRAMME:04X}", str(PROGRAMME)),
    ),
)
