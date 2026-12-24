"""Explicit analogue channel modes. Mono FM broadcast follows ITU-R BS.450, 50 us.

The other widths and de-emphasis constants are receiver settings. Audio SNR is
estimated before output filtering from an adjacent demodulated noise band.
"""

from __future__ import annotations

import wave
from collections.abc import Iterator
from pathlib import Path

import numpy as np
from scipy import signal

from airsweeper.detectors.analogue import CTCSS, ctcss, dcs, speech
from airsweeper.listen.bank import IQ, RATE
from airsweeper.listen.decoder import Call
from airsweeper.listen.sync import Transmission

# Occupied channel allowance in Hz, de-emphasis time in microseconds.
PROFILES = {
    "airband-am": (8000, 0),
    "military-am": (10000, 0),
    "am": (10000, 0),
    "nfm": (12500, 300),
    "amateur-fm": (15000, 300),
    "repeater-fm": (15000, 300),
    "marine-fm": (18000, 300),
    "business-fm": (12500, 300),
    "short-fm": (12500, 300),
    "broadcast-fm": (200000, 50),
    "usb": (3000, 0),
    "lsb": (3000, 0),
}


def rate(mode: str) -> int:
    return 240000 if mode == "broadcast-fm" else RATE


def _filter(x: IQ, mode: str) -> IQ:
    width = PROFILES[mode][0]
    if mode in ("usb", "lsb"):
        if mode == "lsb":
            x = x.conj()
        turn = np.exp(-2j * np.pi * 1600 / RATE * np.arange(x.size)).astype(np.complex64)
        return (
            np.convolve(x * turn, signal.firwin(161, 1450, fs=RATE), "same") * turn.conj()
        ).astype(np.complex64)
    taps = signal.butter(7, width / 2, fs=rate(mode), output="sos")
    return signal.sosfilt(taps, x).astype(np.complex64)


def intervals(iq: IQ, mode: str) -> Iterator[Transmission]:
    """Test 20 ms at a time without treating a continuous call as the floor."""
    _, tau = PROFILES[mode]
    size = rate(mode) // 50
    active = []
    for first in range(0, iq.size, size * 250):
        block = iq[first : first + size * 250]
        if block.size < size:
            break
        x = _filter(block, mode)
        rows = x[: x.size // size * size].reshape(-1, size)
        amplitude = np.abs(rows)
        power = np.mean(amplitude**2, axis=1)
        if mode in ("usb", "lsb"):
            other = _filter(block.conj(), mode)
            quiet = np.mean(np.abs(other[: rows.size].reshape(rows.shape)) ** 2, axis=1)
            on = power > 4 * quiet
        elif not tau:
            # A voice AM carrier survives syllable peaks that would trip FM squelch.
            line = np.abs(np.fft.fft(rows, axis=1)).max(axis=1) / size
            on = line**2 > 0.22 * power
        else:
            # Filtered Gaussian noise has envelope variance around 21% of power.
            on = amplitude.var(axis=1) < 0.14 * power
        active.extend((first // size + np.flatnonzero(on & (power > 1e-14))).tolist())
    if not active:
        return
    hang = 20 if mode in ("usb", "lsb") else 7
    start = last = active[0]
    for i in [*active[1:], active[-1] + hang + 1]:
        if i - last > hang:
            if last - start >= 4:
                yield Transmission(
                    max(0, start - 4) * size, min(iq.size, (last + 5) * size), start * size, mode
                )
            start = i
        last = i


def render(folder: Path, tx: Transmission, iq: IQ) -> tuple[list[Call], dict]:
    mode = tx.mode
    width, tau = PROFILES[mode]
    fs = rate(mode)
    wide = mode == "broadcast-fm"
    ssb = mode in ("usb", "lsb")
    x = _filter(iq[tx.first : tx.stop], mode)
    if tau:
        raw = np.angle(x[1:] * x[:-1].conj()) * (fs / (2 * np.pi))
    else:
        raw = x.real if ssb else np.abs(x)
    audio_rate = 48000 if wide else 8000
    audio = signal.resample_poly(raw, 1, fs // audio_rate)
    # Discard acquisition and release edges from the measurements only.
    begin = int((tx.onset - tx.first) * audio_rate / fs) + audio_rate // 100
    core = audio[begin : max(begin + audio_rate // 12, audio.size - audio_rate // 12)]
    if core.size < audio_rate // 14:
        return [], {}
    f, p = signal.welch(core, audio_rate, nperseg=min(core.size, audio_rate // 25))
    band = (f >= (50 if wide else 300)) & (f <= (14500 if wide else 2900))
    guard = (f >= (16000 if wide else 3350)) & (f <= (17800 if wide else 3750))
    weight = f**2 if tau else np.ones_like(f)
    noise = p[guard].mean() * weight[band].mean() / weight[guard].mean()
    if ssb:
        # The opposite sideband contains no wanted speech.
        other = _filter(iq[tx.first : tx.stop].conj(), mode)
        noise = np.mean(other.real**2) / (band.sum() * (f[1] - f[0]))
    power = p[band].mean()
    if (
        power <= 0
        or power < 4 * noise
        or np.partition(p[band], -3)[-3:].sum() > 0.88 * p[band].sum()
    ):
        return [], {}
    if tau and (np.std(core) < 75 or abs(np.median(core)) > width * 0.32):
        return [], {}
    if not tau and not ssb and np.std(core) < 0.01 * np.mean(core):
        return [], {}
    if not wide and core.size >= 4000:
        voice = speech(core - core.mean(), "rising" if tau else "flat")
        if voice.margin_db <= 0:
            return [], {}
    snr = min(80.0, 10 * np.log10((power - noise) / max(float(noise), 1e-25)))
    fields = {
        "width_hz": width,
        "snr_db": round(float(snr), 2),
        "decoder": "analogue",
        "decoder_version": 1,
    }
    if tau and not wide:
        centred = core - core.mean()
        tone = ctcss(centred)
        if tone is None and centred.size >= 12000:
            # Narrow the noise bandwidth for weak access tones. A persistent line
            # must land on a standard frequency in both halves of the call.
            halves = np.array_split(centred[:32000], 2)
            tones = []
            for part in halves:
                hz, psd = signal.periodogram(part, audio_rate, window="hann", nfft=4 * part.size)
                low = (hz >= 62) & (hz < 260)
                peak_hz = hz[low][np.argmax(psd[low])]
                if psd[abs(hz - peak_hz) < 3].sum() > 0.38 * psd[low].sum():
                    tones.append(peak_hz)
            if len(tones) == 2 and abs(tones[0] - tones[1]) < 0.8:
                nearest = min(CTCSS, key=lambda f: abs(f - np.mean(tones)))
                if abs(nearest - np.mean(tones)) < 0.8:
                    tone = nearest
        code = dcs(centred)
        if code is not None:
            fields["dcs_code"] = f"{code:03d}"
        elif tone:
            fields["ctcss_hz"] = tone
            fields["measurements"] = [{"name": "ctcss_hz", "value": tone, "unit": "Hz"}]
    if tau:
        a = np.exp(-1e6 / (tau * audio_rate))
        audio = signal.lfilter([1 - a], [1, -a], audio)
    limits = [40, 15000] if wide else [290, 3100]
    audio = signal.sosfilt(signal.butter(5, limits, "bandpass", fs=audio_rate, output="sos"), audio)
    peak = float(np.percentile(np.abs(audio), 99.8))
    pcm = np.clip(audio * (27000 / max(peak, 1e-9)), -32767, 32767).astype("<i2")
    path = folder / "audio.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, audio_rate, 0, "NONE", ""))
        stream.writeframes(pcm.tobytes())
    return [Call(path, tx.first, pcm.size / audio_rate)], fields
