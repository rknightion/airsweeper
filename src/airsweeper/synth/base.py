"""What a generator is, and the modulators that several families share.

A generator builds its waveform from the published standard. It must not import anything from airsweeper.detectors, so
that a mistake is less likely to appear on both sides.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import signal

type IQ = NDArray[np.complex64]
type Bits = NDArray[np.uint8]


@dataclass(frozen=True, slots=True)
class Generator:
    type: str
    rate_hz: float
    width_hz: float
    band_hz: tuple[int, int]  # where a scene may place it
    make: Callable[[np.random.Generator, float], IQ]  # unit power on air, zero elsewhere
    min_seconds: float = 1.0
    markers: tuple[str, ...] = ()  # text and numbers inside the message, for the privacy test
    offset_hz: float = 0.0  # middle of the occupied width, relative to the nominal centre
    raster_hz: int = 1  # places in band_hz are whole steps of this from its lower end
    min_rate_hz: int = 0  # some patterns need a wide view even in a short trial


def unit(iq: NDArray[np.complexfloating]) -> IQ:
    """Scale so that the mean power while on air is 1."""
    power = np.abs(iq) ** 2
    on = power > power.max() * 1e-4
    return (iq / np.sqrt(power[on].mean())).astype(np.complex64)


def bits_of(value: int, length: int) -> Bits:
    """Most significant bit first."""
    return np.array([(value >> (length - 1 - i)) & 1 for i in range(length)], np.uint8)


def random_bits(rng: np.random.Generator, count: int) -> Bits:
    return rng.integers(0, 2, count, dtype=np.uint8)


def dibits_to_levels(bits: Bits) -> NDArray[np.float64]:
    """The mapping of most 4-level FSK voice modes: 01 +3, 00 +1, 10 -1, 11 -3."""
    pairs = bits[: bits.size // 2 * 2].reshape(-1, 2)
    return np.array([1.0, 3.0, -1.0, -3.0])[pairs[:, 0] * 2 + pairs[:, 1]]


def rrc_taps(samples_per_symbol: float, alpha: float, span: int = 8) -> NDArray[np.float64]:
    """Root raised cosine, unit gain at DC for a symbol-rate impulse train."""
    half = int(np.ceil(span * samples_per_symbol / 2))
    t = np.arange(-half, half + 1) / samples_per_symbol
    with np.errstate(divide="ignore", invalid="ignore"):
        top = np.sin(np.pi * t * (1 - alpha)) + 4 * alpha * t * np.cos(np.pi * t * (1 + alpha))
        taps = top / (np.pi * t * (1 - (4 * alpha * t) ** 2))
    taps[np.isclose(t, 0)] = 1 - alpha + 4 * alpha / np.pi
    edge = np.isclose(np.abs(4 * alpha * t), 1)
    taps[edge] = (alpha / np.sqrt(2)) * (
        (1 + 2 / np.pi) * np.sin(np.pi / (4 * alpha))
        + (1 - 2 / np.pi) * np.cos(np.pi / (4 * alpha))
    )
    return taps


def shape(symbols: NDArray, sps: int, taps: NDArray[np.float64]) -> NDArray:
    """Turn symbols into a filtered pulse train at sps samples a symbol."""
    train = np.zeros(symbols.size * sps, symbols.dtype if symbols.dtype.kind == "c" else float)
    train[::sps] = symbols
    return signal.fftconvolve(train, taps, mode="same")


def fm(freq_hz: NDArray[np.floating], rate_hz: float) -> IQ:
    """Constant-envelope signal whose frequency follows freq_hz."""
    phase = 2 * np.pi * np.cumsum(freq_hz) / rate_hz
    return np.exp(1j * phase).astype(np.complex64)


def fsk4(
    levels: NDArray[np.float64], sps: int, rate_hz: float, inner_hz: float, alpha: float
) -> IQ:
    """4-level FSK; inner_hz is the deviation of the +1 and -1 levels."""
    return fm(shape(levels, sps, rrc_taps(sps, alpha)) * inner_hz, rate_hz)


def gfsk(bits: Bits, sps: int, rate_hz: float, deviation_hz: float, bt: float) -> IQ:
    """2-level FSK behind a Gaussian filter; bt is bandwidth times bit length, 0 for none."""
    levels = np.repeat(bits.astype(float) * 2 - 1, sps)
    if bt:
        sigma = sps * np.sqrt(np.log(2)) / (2 * np.pi * bt)
        half = int(np.ceil(4 * sigma))
        taps = np.exp(-0.5 * (np.arange(-half, half + 1) / sigma) ** 2)
        levels = np.convolve(levels, taps / taps.sum(), mode="same")
    return fm(levels * deviation_hz, rate_hz)


def speech(rng: np.random.Generator, count: int, rate_hz: float) -> NDArray[np.float64]:
    """Audio with the shape of speech: 300 to 3,000 Hz, in syllables and pauses, peak 1."""
    pitch = 110 + 40 * rng.random()
    t = np.arange(count) / rate_hz
    wander = np.cumsum(rng.standard_normal(count)) / rate_hz
    buzz = signal.sawtooth(2 * np.pi * pitch * t + 40 * wander)
    source = 0.7 * buzz + 0.5 * rng.standard_normal(count)
    sos = signal.butter(4, [300, min(3000, rate_hz * 0.45)], "bandpass", fs=rate_hz, output="sos")
    voiced = signal.sosfilt(sos, source)
    slow = max(2, round(count / rate_hz * 5) + 1)
    syllables = np.interp(t, np.linspace(0, t[-1] + 1e-9, slow), rng.random(slow) ** 1.5)
    pauses = np.interp(t, np.linspace(0, t[-1] + 1e-9, slow), rng.random(slow) > 0.2)
    audio = voiced * (0.08 + syllables) * pauses
    # transmitters compress speech, so that it is loud without exceeding its limit
    audio = np.tanh(audio / (1.5 * float(np.sqrt(np.mean(audio**2))) + 1e-9))
    return audio / max(1e-9, float(np.abs(audio).max()))


def tdma(iq: IQ, rate_hz: float, on_s: float, period_s: float, ramp_s: float = 0.001) -> IQ:
    """Switch a signal on for on_s in every period_s."""
    t = np.arange(iq.size) / rate_hz % period_s
    gate = np.clip(np.minimum(t, on_s - t) / ramp_s, 0, 1)
    return (iq * gate).astype(np.complex64)


def crc(bits: Bits, polynomial: int, width: int, start: int = 0) -> int:
    """Plain bitwise CRC, most significant bit first, no reflection or final XOR."""
    value = start
    top = 1 << (width - 1)
    mask = (1 << width) - 1
    for bit in bits:
        value ^= int(bit) << (width - 1)
        value = ((value << 1) ^ polynomial) & mask if value & top else (value << 1) & mask
    return value
