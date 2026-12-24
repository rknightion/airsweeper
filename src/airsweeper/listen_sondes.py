"""Read one tuned balloon via radiosonde_auto_rx's separate RS decoders."""

import io
import json
import math
import os
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

from airsweeper.listen_readers import ReaderError

NAME = "listen_sondes"
VERSION = 1
PROGRAMS = {
    "rs41": ("rs41mod", "--ptu2", "--jsnsubfrm1"),
    "dfm": ("dfm09mod", "-vv", "--ecc", "--dist", "--auto"),
    "m10": ("m10mod", "--ptu", "-vvv", "-d", "-3"),
    "m20": ("m20mod", "--ptu", "-vvv"),
}
MODES = tuple(PROGRAMS)
UNITS = {
    "temp": "C",
    "pressure": "hPa",
    "humidity": "%",
    "batt": "V",
    "vel_h": "m/s",
    "vel_v": "m/s",
    "heading": "deg",
    "alt": "m",
}


def records(lines, mode):
    """Keep every original JSON field, including optional calibration and auxiliary data."""
    for line in lines.splitlines():
        if not line.startswith(b"{"):
            continue
        try:
            raw = json.loads(line)
            json.dumps(raw, allow_nan=False)
        except ValueError, TypeError:
            continue
        if not isinstance(raw, dict) or not all(k in raw for k in ("id", "frame", "type")):
            continue
        if not str(raw["type"]).lower().startswith(mode) or raw.get("encrypted"):
            continue
        fields = {
            "type": mode,
            "telemetry": raw,
            "timing": "window",
            "parties": [{"scheme": "sonde", "role": "sender", "value": str(raw["id"])}],
            "measurements": [
                {"name": k, "unit": unit, "value": raw[k]}
                for k, unit in UNITS.items()
                if type(raw.get(k)) in (int, float)
            ],
        }
        lat, lon = raw.get("lat"), raw.get("lon")
        if (
            type(lat) in (int, float)
            and type(lon) in (int, float)
            and abs(lat) <= 90
            and abs(lon) <= 180
            and raw.get("sats") != 0
            and (lat or lon)
        ):
            fields.update(latitude=lat, longitude=lon, position_format=mode)
        yield fields


def read(iq, rate, mode):
    if len(iq) < rate // 5:
        return
    program, *flags = PROGRAMS[mode]
    executable = shutil.which(program) or str(
        Path(os.getenv("AUTORX_DIR", "/usr/share/radiosonde_auto_rx")) / program
    )
    audio = np.angle(iq[1:] * iq[:-1].conj())
    target = 96000 if mode in ("m10", "m20") else 48000
    divisor = math.gcd(rate, target)
    pcm = resample_poly(audio, target // divisor, rate // divisor)
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, target, 0, "NONE", ""))
        wav.writeframes((np.clip(pcm, -1, 1) * 30000).astype("<i2").tobytes())
    try:
        output = subprocess.run(
            [executable, *flags, "--json"],
            input=data.getvalue(),
            capture_output=True,
            timeout=90,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReaderError("radiosonde decoder failed") from exc
    for fields in records(output.stdout, mode):
        fields["time_window_s"] = len(iq) / rate
        yield (
            0.0,
            "Hamming"
            if mode == "dfm"
            else "block CRC"
            if mode == "rs41"
            else "Meteomodem checksum",
            fields,
        )
