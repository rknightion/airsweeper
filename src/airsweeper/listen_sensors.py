"""Checked private sensor results from a separate rtl_433 process and the MAXIM-DOW reader."""

import json
import subprocess

import numpy as np
from scipy import ndimage, signal

from airsweeper.detectors import sensors
from airsweeper.diagnostics import run_program
from airsweeper.listen_bursts import spans
from airsweeper.listen_readers import ReaderError
from airsweeper.listen_srd import frames

NAME = "listen_sensors"
VERSION = 5
MODES = ("toyota-tpms", "sensor-rtl433", "tyre-rtl433", "telemetry-crc8", "eurochron")
UNITS = {
    "C": "°C",
    "F": "°F",
    "kPa": "kPa",
    "PSI": "psi",
    "hPa": "hPa",
    "mm": "mm",
    "V": "V",
    "mV": "mV",
    "km_h": "km/h",
    "m_s": "m/s",
    "mph": "mph",
    "deg": "°",
    "W": "W",
    "Wh": "Wh",
    "kWh": "kWh",
    "Hz": "Hz",
    "lux": "lx",
    "in": "in",
    "bar": "bar",
    "Pa": "Pa",
    "A": "A",
    "mA": "mA",
    "s": "s",
}


def typed(event):
    result = dict(event)
    model = event["model"]
    if "id" in event:
        result["parties"] = [
            {"scheme": "rtl433/" + model, "value": str(event["id"]), "role": "device"}
        ]
    measures = []
    for key, value in event.items():
        if type(value) not in (int, float):
            continue
        unit = (
            "%"
            if key == "humidity"
            else next((v for k, v in UNITS.items() if key.endswith("_" + k)), None)
        )
        if unit:
            measures.append({"name": key, "value": value, "unit": unit})
    result["measurements"] = measures
    return result


def external(iq, rate, model=None):
    if model in ("Toyota", "DeltaDore-X3D"):
        for a, b in spans(iq, rate):
            for at, check, data in _external(iq[a:b], rate, model):
                yield a / rate + at, check, data
        return
    if model is not None or rate >= 1_000_000 or len(iq) * 10 >= rate:
        yield from _external(iq, rate, model)
        return
    # A short capture can start inside the preamble. Padding and resampling
    # change the initial level and symbol clock. Check each pass separately
    # so two views of one packet can never supply a repetition.
    primary = list(_external(iq, rate, model))
    yield from primary
    for at, check, data in _external(iq, rate, model, native=True):
        if at >= len(iq) / rate:
            continue
        # The two block sizes can move rtl_433's reported time by a
        # substantial fraction of a short clip. Match equal reports once
        # per occurrence and keep the greater multiplicity from either pass.
        for i, (_, _, fields) in enumerate(primary):
            if data == fields:
                primary.pop(i)
                break
        else:
            yield at, check, data


def _external(iq, rate, model, *, native=False):
    if len(iq) == 0 or not (peak := float(np.max(np.abs(iq)))):
        return
    repeated = model == "Eurochron-TH"
    if repeated:
        iq = signal.resample_poly(iq, 250000, rate)
        rate = 250000
        iq = signal.oaconvolve(iq, signal.firwin(151, 24000, fs=rate), "same")
        peak = float(np.max(abs(iq)))
        if not peak:
            return
    original_rate = rate
    short = model is None and rate < 1_000_000 and len(iq) * 10 < rate
    if not native and model is None and rate < 1_000_000:
        # The external SCM decoder needs finer timing for the Manchester edges.
        iq = np.asarray(iq)
        if iq.dtype == np.complex64:
            # The same filter on two real columns avoids complex arithmetic.
            columns = np.ascontiguousarray(iq).view(np.float32).reshape(-1, 2)
            iq = signal.resample_poly(columns, 1_000_000, rate, axis=0).view(np.complex64).ravel()
        else:
            # Preserve the input precision of other callers until PCM conversion.
            iq = signal.resample_poly(iq, 1_000_000, rate)
        rate = 1_000_000
        peak = float(np.max(abs(iq)))
    samples = np.ascontiguousarray(iq, dtype=np.complex64).view(np.float32)
    pad = 0 if native else int((0.05 if model in ("Toyota", "DeltaDore-X3D") else 0.6) * rate)
    pcm = np.pad((samples * (28000 / peak)).astype("<i2"), 2 * pad)
    cmd = [
        "rtl_433",
        "-f",
        "100000000",
        "-r",
        "cs16:-",
        "-s",
        str(rate),
        "-M",
        "time:rel:usec",
        "-M",
        "level",
        "-F",
        "json",
    ]
    if repeated:
        cmd.extend(["-R", "129"])
    try:
        out = run_program(cmd, input=pcm.tobytes(), capture_output=True, check=True, timeout=120)
    except OSError, subprocess.SubprocessError:
        raise ReaderError("rtl_433 failed to read the channel") from None
    accepted = []
    for line in out.stdout.splitlines():
        if not line.startswith(b"{"):
            continue
        event = json.loads(line)
        name = event.get("model")
        if not name or (model and name != model):
            continue
        bits = sensors.table().get(name, ("", 0))[1]
        mic = event.get("mic")
        if not repeated and (
            bits < 8
            or mic not in ("CRC", "CHECKSUM", "CRC/Checksum", "CHECKSUM/CRC", "DIGEST", "HASH")
        ):
            continue
        if any(event.get(k) for k in ("encrypted", "protected")):
            continue
        tones = sensors._tones(event)
        if tones and min(abs(f - 100000000) for f in tones) > original_rate * 0.28:
            continue
        # A short cut can put just one FSK tone in the passband.
        # Require the pair to be centred on this channel on both passes.
        if short and len(tones) == 2 and abs(sum(tones) / 2 - 100000000) > original_rate * 0.2:
            continue
        accepted.append(event)
    for event in sensors.confirmed(accepted):
        bits = sensors.table().get(event["model"], ("", 0))[1]
        mic = event.get("mic")
        delay = max(0.0, sensors._start(event) - pad / rate)
        # Receiver frequency is a synthetic reference, never a device field.
        event = {k: v for k, v in event.items() if k not in sensors.RECEPTION}
        yield (
            delay,
            "repetition only" if repeated else f"rtl_433 {mic} ({bits} bits)",
            typed(event),
        )


def read(iq, rate, mode):
    if mode not in MODES:
        raise ValueError("unknown sensor")
    if mode == "eurochron":
        for delay, row in observations(iq, rate):
            yield delay, None, {**row["decoded"], "certainty": "measured", "modulation": "OOK"}
        return
    if mode == "telemetry-crc8":
        for delay, frame, baud in frames(iq, rate, mode):
            yield (
                delay,
                "CRC-8/MAXIM-DOW",
                {
                    "frame_hex": frame.wire.hex(),
                    "symbol_rate": baud,
                    "layout": "seven data octets and CRC, unchecked prefix omitted",
                    "sequence": frame.sequence,
                    "body_hex": frame.wire[:-1].hex(),
                },
            )
    elif mode == "tyre-rtl433":
        yield from tyres(iq, rate)
    else:
        yield from external(iq, rate, "Toyota" if mode == "toyota-tpms" else None)


def tyres(iq, rate):
    # Toyota needs the surrounding channel. A louder neighbour masks the
    # shorter BMW bursts, so scale those separately at 500 ksample/s.
    for row in external(iq, rate):
        if row[2]["model"] == "Toyota":
            yield row
    step = max(1, round(rate / 2000))
    count = len(iq) // step
    if count < 8:
        return
    power = (abs(iq[: count * step]) ** 2).reshape(count, step).mean(axis=1)
    active = ndimage.maximum_filter1d(power > 4 * np.percentile(power, 10), 3)
    edges = np.flatnonzero(np.diff(np.r_[False, active, False])).reshape(-1, 2)
    for first, stop in edges:
        # A 5.5 ms transmission plus one half-ms block at each edge.
        if not 10 <= stop - first <= 16:
            continue
        start = max(0, first - 3) * step
        burst = iq[start : (stop + 3) * step]
        samples = signal.resample_poly(burst, 500000, rate)
        # rtl_433 can report the start of the padded cut. Time this single
        # burst at the first active block before the maximum filter.
        onset = (first + 1) * step if first else 0
        for _, check, fields in external(samples, 500000, "BMW-GEN5"):
            yield float(onset / rate), check, fields


def observations(iq, rate):
    """An unverified model hint. No integrity check exists for this pulse train."""
    for delay, _, fields in external(iq, rate, "Eurochron-TH"):
        yield (
            delay,
            {
                "modulation": "OOK",
                "variant": "Eurochron-TH compatible",
                "passed": False,
                "decoded": fields,
            },
        )
