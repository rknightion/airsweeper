"""Explicit analogue channel modes. Mono FM broadcast follows ITU-R BS.450, 50 us.

The other widths and de-emphasis constants are receiver settings. Audio SNR is
estimated before output filtering from an adjacent demodulated noise band.
"""

from __future__ import annotations

import mmap
import tempfile
import wave
from collections.abc import Iterator
from pathlib import Path

import numpy as np
from scipy import signal

from airsweeper.detectors.analogue import CTCSS, ctcss, dcs_readings, speech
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


# Each frame is 20 ms. Keep RF workspace independent of the call length.
BLOCK_FRAMES = 50


def _blocks(iq: IQ, step: int, guard: int = 0) -> Iterator[tuple[int, int, IQ]]:
    # File-backed input can otherwise leave the whole recording resident.
    owner = iq
    while isinstance(owner.base, np.ndarray):
        owner = owner.base
    mapping = owner.base
    for i in range(0, iq.size, step):
        left = max(0, i - guard)
        yield i - left, min(step, iq.size - i), iq[left : i + step + guard]
        if (
            isinstance(mapping, mmap.mmap)
            and not owner.flags.writeable
            and hasattr(mapping, "madvise")
        ):
            mapping.madvise(mmap.MADV_DONTNEED)


def mean_power(iq: IQ) -> float:
    energy = sum(float(np.sum(np.abs(x) ** 2, dtype=np.float64)) for _, _, x in _blocks(iq, 240000))
    return energy / iq.size if iq.size else 0.0


def _filtered(iq: IQ, mode: str, *, opposite: bool = False) -> Iterator[IQ]:
    fs = rate(mode)
    step = BLOCK_FRAMES * (fs // 50)
    if mode in ("usb", "lsb"):
        # A centred FIR needs both shoulders. Modulate its taps so that the
        # oscillator phase does not restart when the input block changes.
        sign = 1 if (mode == "usb") != opposite else -1
        taps = signal.firwin(161, 1450, fs=fs) * np.exp(
            sign * 2j * np.pi * 1600 / fs * np.arange(-80, 81)
        )
        for left, count, x in _blocks(iq, step, 80):
            y = np.convolve(x, taps, "full")
            start = left + 80
            yield y[start : start + count].astype(np.complex64)
        return
    sos = signal.butter(7, PROFILES[mode][0] / 2, fs=fs, output="sos")
    state = np.zeros((len(sos), 2), dtype=np.complex128)
    for _, _, x in _blocks(iq, step):
        y, state = signal.sosfilt(sos, x, zi=state)
        yield y.astype(np.complex64)


def _active(iq: IQ, mode: str) -> Iterator[int]:
    size = rate(mode) // 50
    other = _filtered(iq, mode, opposite=True)
    first = 0
    for x in _filtered(iq, mode):
        if x.size < size:
            break
        rows = x[: x.size // size * size].reshape(-1, size)
        amplitude = np.abs(rows)
        power = np.mean(amplitude**2, axis=1)
        if mode in ("usb", "lsb"):
            quiet = np.mean(np.abs(next(other)[: rows.size].reshape(rows.shape)) ** 2, axis=1)
            on = power > 4 * quiet
        elif not PROFILES[mode][1]:
            # A voice AM carrier survives syllable peaks that would trip FM squelch.
            line = np.abs(np.fft.fft(rows, axis=1)).max(axis=1) / size
            on = line**2 > 0.22 * power
        else:
            # Filtered Gaussian noise has envelope variance around 21% of power.
            on = amplitude.var(axis=1) < 0.14 * power
        for i in np.flatnonzero(on & (power > 1e-14)):
            yield first + int(i)
        first += len(rows)


def intervals(iq: IQ, mode: str) -> Iterator[Transmission]:
    """Test 20 ms at a time without treating a continuous call as the floor."""
    size = rate(mode) // 50
    hang = 20 if mode in ("usb", "lsb") else 7
    start = last = -1
    for i in _active(iq, mode):
        if start < 0 or i - last > hang:
            if last - start >= 4:
                yield Transmission(
                    max(0, start - 4) * size, min(iq.size, (last + 5) * size), start * size, mode
                )
            start = i
        last = i
    if last - start >= 4:
        yield Transmission(
            max(0, start - 4) * size, min(iq.size, (last + 5) * size), start * size, mode
        )


def _demodulate(iq: IQ, mode: str, audio_rate: int) -> Iterator[np.ndarray]:
    """Carry the FM phase difference and the decimator FIR across RF blocks."""
    fs = rate(mode)
    dec = fs // audio_rate
    taps = signal.firwin(20 * dec + 1, 1 / dec, window=("kaiser", 5.0))
    state = np.zeros(len(taps) - 1)
    # A centred low-pass has ten output samples of delay. Flush the tail once.
    offset = 10 * dec
    previous = None
    for x in _filtered(iq, mode):
        if PROFILES[mode][1]:
            if previous is not None:
                x = np.concatenate((previous, x))
            previous = x[-1:].copy()
            raw = np.angle(x[1:].astype(np.complex128) * x[:-1].conj()) * (fs / (2 * np.pi))
        else:
            raw = x.real if mode in ("usb", "lsb") else np.abs(x)
        if not raw.size:
            continue
        y, state = signal.lfilter(taps, [1.0], raw, zi=state)
        yield y[offset::dec]
        offset = (offset - len(y)) % dec
    tail, _ = signal.lfilter(taps, [1.0], np.zeros(10 * dec), zi=state)
    yield tail[offset::dec]


def _measure(audio: np.ndarray, iq: IQ, mode: str, audio_rate: int, begin: int, end: int) -> dict:
    width, tau = PROFILES[mode]
    wide = mode == "broadcast-fm"
    ssb = mode in ("usb", "lsb")
    core = audio[begin:end]
    if core.size < audio_rate // 14:
        return {}
    f, p = signal.welch(core, audio_rate, nperseg=min(core.size, audio_rate // 25))
    band = (f >= (50 if wide else 300)) & (f <= (14500 if wide else 2900))
    guard = (f >= (16000 if wide else 3350)) & (f <= (17800 if wide else 3750))
    weight = f**2 if tau else np.ones_like(f)
    noise = p[guard].mean() * weight[band].mean() / weight[guard].mean()
    if ssb:
        # The opposite sideband contains no wanted speech.
        energy = sum(
            float(np.sum(x.real**2, dtype=np.float64)) for x in _filtered(iq, mode, opposite=True)
        )
        noise = energy / iq.size / (band.sum() * (f[1] - f[0]))
    power = p[band].mean()
    if (
        power <= 0
        or power < 4 * noise
        or np.partition(p[band], -3)[-3:].sum() > 0.88 * p[band].sum()
    ):
        return {}
    if tau and (np.std(core) < 75 or abs(np.median(core)) > width * 0.32):
        return {}
    if not tau and not ssb and np.std(core) < 0.01 * np.mean(core):
        return {}
    if not wide and core.size >= 4000:
        voice = speech(core - core.mean(), "rising" if tau else "flat")
        if voice.margin_db <= 0:
            return {}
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
        codes = dcs_readings(centred)
        if codes:
            fields["dcs_code"], fields["inverted"] = codes[0]
            fields["alternatives"] = [{"code": v, "inverted": inv} for v, inv in codes[1:]]
        elif tone:
            fields["ctcss_hz"] = tone
            fields["measurements"] = [{"name": "ctcss_hz", "value": tone, "unit": "Hz"}]
    return fields


def _windows(blocks: Iterator[np.ndarray], size: int) -> Iterator[np.ndarray]:
    """Fixed measurement periods, independent of the RF processing block size."""
    window = np.empty(size)
    used = 0
    for block in blocks:
        while block.size:
            n = min(size - used, block.size)
            window[used : used + n] = block[:n]
            used += n
            block = block[n:]
            if used == size:
                yield window
                used = 0
    if used:
        yield window[:used]


def render(folder: Path, tx: Transmission, iq: IQ) -> tuple[list[Call], dict]:
    mode = tx.mode
    _, tau = PROFILES[mode]
    fs = rate(mode)
    wide = mode == "broadcast-fm"
    audio_rate = 48000 if wide else 8000
    dec = fs // audio_rate
    limits = [40, 15000] if wide else [290, 3100]
    sos = signal.butter(5, limits, "bandpass", fs=audio_rate, output="sos")
    if tau:
        a = np.exp(-1e6 / (tau * audio_rate))
        sos = np.vstack(([1 - a, 0, 0, 1, -a, 0], sos))
    state = np.zeros((len(sos), 2))
    data = iq[tx.first : tx.stop]
    total = (data.size - int(bool(tau)) + dec - 1) // dec
    begin = (tx.onset - tx.first) // dec + audio_rate // 100
    end = max(begin + audio_rate // 12, total - audio_rate // 12)
    fields: dict = {}
    peak = 0.0
    count = 0
    window = 4 * audio_rate
    # One gain for the entire call. Spool filtered floats to disk and convert
    # in chunks once the loudest window is known. ffmpeg streams the WAV.
    with tempfile.TemporaryFile(dir=folder) as scratch:
        for audio in _windows(_demodulate(data, mode, audio_rate), window):
            # A short trailing fragment must not admit a long rejected carrier.
            if not count or audio.size >= audio_rate // 2:
                part = data[count * dec : (count + audio.size) * dec]
                result = _measure(
                    audio, part, mode, audio_rate, max(0, begin - count), max(0, end - count)
                )
                if result and (not fields or result["snr_db"] > fields["snr_db"]):
                    fields = result
            y, state = signal.sosfilt(sos, audio, zi=state)
            peak = max(peak, float(np.percentile(np.abs(y), 99.8)))
            scratch.write(y.astype(np.float32).tobytes())
            count += audio.size
        if not fields:
            return [], {}
        scratch.seek(0)
        path = folder / "audio.wav"
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, audio_rate, 0, "NONE", ""))
            while raw := scratch.read(window * 4):
                samples = np.frombuffer(raw, dtype=np.float32)
                pcm = np.clip(samples * (27000 / max(peak, 1e-9)), -32767, 32767).astype("<i2")
                stream.writeframesraw(pcm.tobytes())
    return [Call(path, tx.first, count / audio_rate)], fields
