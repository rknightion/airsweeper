"""Cospas-Sarsat C/S T.001 issue 4, revision 7, Annex A. First generation only."""

from itertools import pairwise

import numpy as np
from scipy import ndimage

from airsweeper.detectors.satellite import Beacon406
from airsweeper.model import Certainty

NAME = "listen_satellite"
VERSION = 1
MODES = ("beacon-406", "beacon-homing")
_USER = (
    "orbitography",
    "aviation",
    "maritime",
    "serial",
    "national",
    "reserved",
    "radio call sign",
    "test",
)
_LOCATION = (
    "spare",
    "spare",
    "EPIRB MMSI",
    "ELT aircraft",
    "ELT serial",
    "ELT operator",
    "EPIRB serial",
    "PLB serial",
    "national ELT",
    "ELT(DT)",
    "national EPIRB",
    "national PLB",
    "ship security",
    "RLS",
    "standard test",
    "national test",
)


def _point(data, lat, lon):
    if abs(lat) <= 90 and abs(lon) <= 180:
        data.update(latitude=lat, longitude=lon, position_format="beacon-406")


def _delta(bits):
    minutes, seconds = int(bits[1:-4], 2), int(bits[-4:], 2)
    if seconds == 15 or minutes == 31:
        return 0
    return (1 if bits[0] == "1" else -1) * (minutes * 60 + seconds * 4) / 3600


def _fields(bits, test, hz):
    # Annex A numbers bits from one. Preserve the six unchecked short-tail bits separately.
    b = " " + "".join(str(int(x)) for x in bits)

    def n(first, last):
        return int(b[first : last + 1], 2)

    long = len(bits) == 144
    user = b[26] == "1"
    code = n(37, 39 if user else 40)
    data = {
        "type": "beacon-406",
        "variant": (_USER if user else _LOCATION)[code],
        "protocol_code": code,
        "country_code": n(27, 36),
        "user_protocol": user,
        "self_test": test,
        "long": long,
        "bch1": n(86, 106),
        "frame_hex": np.packbits(bits[24 : 144 if long else 106]).tobytes().hex(),
        "layout": "MSB first from bit 25 through BCH, zero padded at right",
        "measurements": [{"name": "carrier_offset", "value": hz, "unit": "Hz"}],
    }
    if long:
        data["bch2"] = n(133, 144)
    else:
        data["unchecked_tail"] = b[107:113]
    identity = b[26:86]
    if user:
        data["identification_bits"] = b[40:84]
        data["auxiliary"] = n(84, 85)
        if code == 3:
            data.update(serial_type=n(40, 42), certificate_flag=n(43, 43))
            if n(40, 42) in (0, 2, 4, 6):
                data["serial"] = n(44, 63)
            if n(43, 43):
                data["certificate"] = n(74, 83)
        if long and code in (1, 2, 3, 6):
            data["internal_navigation"] = bool(n(107, 107))
            if n(116, 119) < 15 and n(129, 132) < 15:
                _point(
                    data,
                    (-1) ** n(108, 108) * (n(109, 115) + n(116, 119) / 15),
                    (-1) ** n(120, 120) * (n(121, 128) + n(129, 132) / 15),
                )
    elif long and code in (9, 13):
        identity = b[26:67] + "0111111110111111111"
        data.update(identification_bits=b[41:67], identity_type=n(41, 42))
        lat, lon = n(68, 75) / 2, n(77, 85) / 2
        if code == 9:
            data.update(activation=n(107, 108), altitude_code=n(109, 112), freshness=n(113, 114))
            if not n(113, 114):
                data["rotating_bits"] = b[115:133]
        else:
            data.update(
                internal_navigation=bool(n(107, 107)), homing=bool(n(108, 108)), rls=n(109, 114)
            )
        if code == 13 or n(113, 114):
            lat += _delta(b[115:124])
            lon += _delta(b[124:133])
        _point(data, (-1) ** n(67, 67) * lat, (-1) ** n(76, 76) * lon)
    elif long and code in (2, 3, 4, 5, 6, 7, 12, 14, 8, 10, 11, 15):
        national = code in (8, 10, 11, 15)
        if national:
            identity = b[26:59] + "011111110000001111111100000"
            data.update(national_id=n(41, 58), national_use=n(127, 132))
            lat = n(60, 66) + n(67, 71) / 30
            lon = n(73, 80) + n(81, 85) / 30
            south, west = n(59, 59), n(72, 72)
            split = 120
        else:
            identity = b[26:65] + "011111111101111111111"
            data["identification_bits"] = b[41:65]
            if code in (2, 12):
                data.update(mmsi_suffix=n(41, 60), beacon_number=n(61, 64))
            elif code == 3:
                data["aircraft_address"] = f"{n(41, 64):06X}"
            elif code in (4, 6, 7):
                data.update(certificate=n(41, 50), serial=n(51, 64))
            elif code == 5:
                data.update(operator_bits=b[41:56], serial=n(56, 64))
            lat, lon = n(66, 74) / 4, n(76, 85) / 4
            south, west = n(65, 65), n(75, 75)
            split = 123
        data.update(internal_navigation=bool(n(111, 111)), homing=bool(n(112, 112)))
        if (
            n(107, 109) == 6
            and (national or n(110, 110))
            and (not national or (n(67, 71) < 30 and n(81, 85) < 30))
        ):
            if n(110, 110):
                lat += _delta(b[113:split])
                lon += _delta(b[split : split + split - 113])
            _point(data, (-1) ** south * lat, (-1) ** west * lon)
    else:
        data["pdf1"] = b[26:86]
        return data
    beacon = f"{int(identity, 2):015X}"
    data.update(
        beacon_id=beacon, parties=[{"scheme": "beacon-406", "role": "sender", "value": beacon}]
    )
    return data


def read(iq, rate, mode):
    """Read checked bursts from a single tuned beacon channel."""
    if mode not in MODES or rate < 12000:
        raise ValueError("expected a beacon channel at 12 kHz or more")
    if mode == "beacon-homing":
        yield from homing(iq, rate)
        return
    if len(iq) < rate * 0.4:
        return
    power = ndimage.uniform_filter1d(abs(iq) ** 2, round(0.004 * rate))
    floor = float(np.percentile(power, 10))
    peak = float(power.max())
    if peak < max(1e-12, 1.5 * floor):
        return
    mask = power > floor + 0.3 * (peak - floor)
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)
    decoder = Beacon406()
    for start, stop in edges:
        if not 0.4 * rate < stop - start < 0.58 * rate:
            continue
        result = decoder.burst(iq[start : stop + round(0.006 * rate)], rate)
        if result is None:
            continue
        certainty, long, test, bits, hz = result
        if certainty != Certainty.DECODED or abs(hz) > 5000:
            continue
        yield int(start) / rate, "BCH-1 and BCH-2" if long else "BCH-1", _fields(bits, test, hz)


def homing(iq, rate):
    """Measure repeated descending AM sweeps on 121.5 or 243 MHz. No digital identity."""
    from scipy.signal import find_peaks, resample_poly

    if len(iq) < rate * 0.85:
        return
    env = resample_poly(abs(iq), 4000, rate)
    if np.std(env) < 0.2 * np.mean(env):
        return
    frames = np.lib.stride_tricks.sliding_window_view(env, 100)[::20]
    power = abs(np.fft.rfft((frames - frames.mean(1, keepdims=True)) * np.hanning(100), 200)) ** 2
    bins = power[:, 14:82].argmax(1) + 14
    good = power[np.arange(len(bins)), bins] > 0.17 * power.sum(1)
    hz = bins * 20
    resets = find_peaks(np.diff(hz), height=400, distance=40)[0] + 1
    # Silence at either file edge is not a reset between two sweeps.
    resets = [
        i
        for i in resets
        if 6 <= i < len(good) - 6 and good[i - 6 : i - 2].all() and good[i + 2 : i + 6].all()
    ]
    for left, right in pairwise(resets):
        if not 49 <= right - left <= 101:
            continue
        section = hz[left:right]
        if (
            good[left:right].mean() < 0.85
            or np.corrcoef(section, np.arange(len(section)))[0, 1] > -0.9
        ):
            continue
        span = int(np.max(section) - np.min(section))
        if span >= 640:
            yield (
                left / 200,
                None,
                {
                    "type": "beacon-homing",
                    "certainty": "measured",
                    "modulation": "AM",
                    "sync": "descending sweep",
                    "measurements": [
                        {"name": "sweep_span", "unit": "Hz", "value": span},
                        {"name": "sweep_rate", "unit": "Hz", "value": 200 / (int(right - left))},
                    ],
                },
            )
