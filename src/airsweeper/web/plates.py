"""Small channel cuts, spectrograms and demodulated previews from local SigMF."""

from __future__ import annotations

import io
import json
import struct
import wave
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from scipy.signal import resample_poly

from airsweeper.sigmf import Reader, read_meta


def png(levels: np.ndarray) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    h, w = levels.shape
    header = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    rgb = np.stack([levels**2, levels**0.65, 0.2 + 0.65 * np.sin(np.pi * levels)], axis=-1)
    lines = b"".join(b"\0" + line.tobytes() for line in (rgb * 255).astype("u1"))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(lines))
        + chunk(b"IEND", b"")
    )


def plot(iq: np.ndarray, bins: int, columns: int) -> bytes:
    bins = min(iq.size, bins)
    starts = np.linspace(0, len(iq) - bins, columns, dtype=int)
    windows = np.lib.stride_tricks.sliding_window_view(iq, bins)[starts]
    power = np.abs(np.fft.fftshift(np.fft.fft(windows * np.hanning(bins)), axes=1))
    db = 20 * np.log10(power + 1e-12)
    floor = np.percentile(db, 30)
    return png(np.clip((db - floor) / max(20, float(db.max() - floor)), 0, 1).T[::-1])


def wav(trace: np.ndarray, rate: int) -> bytes:
    sound = resample_poly(trace - trace.mean(), 16000, rate)
    stream = io.BytesIO()
    with wave.open(stream, "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        out.writeframes(
            (sound * 30000 / max(1e-9, float(np.max(np.abs(sound))))).astype("<i2").tobytes()
        )
    return stream.getvalue()


def render(
    path: Path,
    hz: int,
    width: int,
    offset: float,
    details: dict[str, Any],
    *,
    sound: bool,
    am: bool,
    baud: float = 0,
) -> dict[str, tuple[str, bytes]]:
    meta = read_meta(path)
    rate = meta.rate_hz
    delta = hz - meta.centre_hz
    if abs(delta) > rate / 2 or meta.removed:
        return {}
    step = max(1, rate // max(24000, width * 2))
    while rate % step:
        step -= 1
    output = rate // step
    size = min(rate * 2, step * 192000, 4_000_000)
    start = max(0, round(offset * rate) - min(rate // 20, size // 4))
    with Reader(path.parent, meta) as reader:
        samples = reader.read(start, size)
    if samples.size < 64 * step:
        return {}
    base = samples * np.exp(-2j * np.pi * delta / rate * np.arange(samples.size))
    iq = resample_poly(base, 1, step) if step > 1 else base
    stamp = (datetime.fromisoformat(meta.start) + timedelta(seconds=start / rate)).isoformat()
    info = {
        "global": {"core:datatype": "ci16_le", "core:sample_rate": output, "core:version": "1.0.0"},
        "captures": [{"core:sample_start": 0, "core:frequency": hz, "core:datetime": stamp}],
        "annotations": [],
    }
    values = np.ascontiguousarray(iq, dtype=np.complex64).view(np.float32)
    data = np.clip(np.rint(values * 32768), -32768, 32767).astype("<i2").tobytes()
    length = min(len(iq), max(64, int(output * 0.05)))
    energy = np.cumsum(np.r_[0, np.abs(iq) ** 2])
    peak = int(np.argmax(energy[length:] - energy[:-length]))
    burst = iq[peak : peak + length]
    details.update(rate=output, seconds=round(len(iq) / output, 5), offset=round(peak / output, 5))
    files = {
        "iq": (".sigmf-data", data),
        "iqmeta": (".sigmf-meta", json.dumps(info).encode()),
        "long": (".png", plot(iq, 256, 768)),
        "thumb": (".png", plot(iq, 96, 240)),
        "burst": (".png", plot(burst, 128, 512)),
    }
    if length < len(iq):
        info["captures"][0]["core:datetime"] = (
            datetime.fromisoformat(stamp) + timedelta(seconds=peak / output)
        ).isoformat()
        files["clip"] = (".sigmf-data", data[4 * peak : 4 * (peak + length)])
        files["clipmeta"] = (".sigmf-meta", json.dumps(info).encode())
    details["burst_ms"] = round(length * 1000 / output, 2)
    trace = np.abs(iq) if am else np.angle(iq[1:] * iq[:-1].conj())
    if sound:
        files["audio"] = (".wav", wav(trace, output))
        details["demod"] = "AM envelope" if am else "FM discriminator"
    if 0 < baud <= output / 2:
        period = output / baud
        phase = (np.arange(len(trace)) / period) % 2
        eye = np.histogram2d(trace, phase, bins=(128, 256))[0]
        files["eye"] = (".png", png(np.sqrt(eye[::-1] / max(1, float(eye.max())))))
    return files
