"""Private Cospas-Sarsat second-generation reader. C/S T.018 issue 1 rev 7, sections 2 and 3 and Annex B."""

from functools import cache
from math import gcd

import numpy as np
from scipy.signal import find_peaks, oaconvolve, resample_poly

from airsweeper.detectors.reed_solomon import ReedSolomon

NAME = "listen_sgb"
VERSION = 1
MODES = ("beacon-406-sgb",)
RATE = 153600
LEAD = 6400 * 4
BCH = ReedSolomon(0x11D, 1)
CHECK = "BCH(250,202)"
BAUDOT = dict(
    zip(
        [
            56,
            51,
            46,
            50,
            48,
            54,
            43,
            37,
            44,
            58,
            62,
            41,
            39,
            38,
            35,
            45,
            61,
            42,
            52,
            33,
            60,
            47,
            57,
            55,
            53,
            49,
            36,
            24,
            23,
            13,
            29,
            25,
            16,
            10,
            1,
            21,
            28,
            12,
            3,
        ],
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ -/0123456789",
        strict=True,
    )
)


@cache
def spreading(test):
    """Table 2.2, output X0 before shifting. Four samples per chip, Q two samples behind."""

    def codes(seed):
        word = np.empty(38400, np.float32)
        for i in range(word.size):
            word[i] = 1 - 2 * (seed & 1)
            seed = (seed >> 1) | (((seed ^ (seed >> 18)) & 1) << 22)
        return np.repeat(word, 4)

    a, b = (0x52C9F0, 0x3CE928) if test else (1, 0x1AC1FC)
    return codes(a) + 1j * np.roll(codes(b), 2)


def fields(bits, test, hz):
    # The binary BCH code has consecutive roots 1..12 in GF(256). Use one field
    # element per bit, then reject any non-binary correction.
    fixed = BCH.correct(bits, 12)
    if fixed is None or max(fixed) > 1:
        return None
    b = " " + "".join(map(str, fixed))

    def n(i, j):
        return int(b[i : j + 1], 2)

    kind = n(91, 93)
    rotating = n(155, 158)
    if n(31, 40) > 999 or n(141, 154) != (0 if rotating == 15 else 16383):
        return None
    vessel = b[91:138] if kind != 4 else b[91:118] + "0" * 20
    identifier = f"{int('1' + b[31:41] + '101' + b[1:31] + b[43] + vessel, 2):023X}"
    data = {
        "type": MODES[0],
        "variant": ("ELT", "EPIRB", "PLB", "ELT(DT)", "spare", "spare", "spare", "system")[
            n(138, 140)
        ],
        "beacon_id": identifier,
        "country_code": n(31, 40),
        "certificate": n(1, 16),
        "serial": n(17, 30),
        "homing": bool(n(41, 41)),
        "rls": bool(n(42, 42)),
        "test_protocol": bool(n(43, 43)),
        "self_test": test,
        "identity_type": kind,
        "identity_bits": b[94:138],
        "rotating_id": rotating,
        "rotating_bits": b[159:203],
        "bch": n(203, 250),
        "corrected_bits": sum(a != c for a, c in zip(bits, fixed, strict=True)),
        "frame_hex": f"{int(b, 2):064x}",
        "layout": "six leading zero bits then 250 bits MSB first",
        "parties": [{"role": "sender", "scheme": MODES[0], "value": identifier}],
        "measurements": [{"name": "carrier_offset", "unit": "Hz", "value": float(hz)}],
    }
    if kind == 1:
        data.update(mmsi=n(94, 123), ais_suffix=n(124, 137))
    if kind in (2, 3):
        data["call_sign" if kind == 2 else "registration"] = "".join(
            BAUDOT.get(n(i, i + 5), "?") for i in range(94, 136, 6)
        ).strip()
    if kind == 4:
        data["aircraft_address"] = f"{n(94, 117):06X}"
    if kind == 5:
        data.update(
            operator="".join(BAUDOT.get(32 + n(i, i + 4), "?") for i in range(94, 109, 5)),
            aircraft_serial=n(109, 120),
        )
    lat, lon = n(45, 66) / 32768, n(68, 90) / 32768
    if lat <= 90 and lon <= 180:
        data.update(
            position_format=MODES[0],
            latitude=(-1) ** n(44, 44) * lat,
            longitude=(-1) ** n(67, 67) * lon,
        )
    if rotating == 0:
        data.update(
            elapsed_hours=n(159, 164),
            location_age_code=n(165, 175),
            hdop_code=n(186, 189),
            vdop_code=n(190, 193),
            activation=n(194, 195),
            battery_code=n(196, 198),
            gnss=n(199, 200),
        )
        if n(176, 185) != 1023:
            data["altitude_m"] = n(176, 185) * 16 - 400
    return data


def _burst(x, code, test):
    # Measure phase over short coherent pieces of the known preamble. The
    # shortest allowed carrier rotation period is longer than a piece.
    phasors = (x[:LEAD] * code[:LEAD].conj()).reshape(-1, 32).mean(1)
    slope = np.angle(np.vdot(phasors[:-1], phasors[1:])) / 32
    if abs(slope) * RATE > 2 * np.pi * 1300:
        return None
    t = np.arange(len(phasors)) * 32 + 15.5
    residual = phasors * np.exp(-1j * slope * t)
    correction, phase = np.polyfit(
        t, np.unwrap(np.angle(residual.reshape(-1, 16).mean(1))).repeat(16), 1
    )
    slope += correction
    z = x * np.exp(-1j * (np.arange(RATE) * slope + phase))
    # Track residual carrier phase with decisions on each odd/even bit pair.
    for slip in (0, 1, -1, 2, -2, 3, -3):
        pos = np.arange(LEAD, RATE)
        samples = z[np.minimum(pos + np.rint(slip * pos / RATE).astype(int), RATE - 1)]
        i = (samples * code.real[LEAD:]).reshape(125, 1024).sum(1)
        q = (-1j * samples * code.imag[LEAD:]).reshape(125, 1024).sum(1)
        angle = np.unwrap(np.angle(i * i + q * q)) / 2
        turn = np.exp(-1j * angle)
        bits = np.column_stack(((turn * i).real < 0, (turn * q).real < 0)).astype("u1")
        result = fields(bits.tobytes(), test, slope * RATE / (2 * np.pi))
        if result:
            return result
    return None


def read(iq, rate, mode):
    """Differential preamble correlation avoids a search over carrier offsets."""
    if mode not in MODES or rate < 76800:
        raise ValueError("expected a second-generation beacon channel at 76.8 kS/s or above")
    if len(iq) < rate - 2:
        return
    factor = gcd(rate, RATE)
    x = resample_poly(iq, RATE // factor, rate // factor)
    x = np.pad(x, (0, 4))
    diff = x[4:] * x[:-4].conj()
    total = np.r_[0.0, np.cumsum(abs(diff), dtype=float)]
    width = LEAD - 4
    size = len(x) - RATE + 1
    norm = total[width : width + size] - total[:size]
    for test in (False, True):
        code = spreading(test)
        ref = code[4:LEAD] * code[:width].conj()
        corr = abs(oaconvolve(diff, ref[::-1].conj(), mode="valid")[:size])
        strength = corr / (2 * np.maximum(norm, max(1e-12, norm.max() * 1e-4)))
        peaks, _ = find_peaks(np.r_[0.0, strength, 0.0], height=0.12, distance=LEAD)
        for index in peaks - 1:
            data = _burst(x[index : index + RATE], code, test)
            if data is not None:
                yield int(index) / RATE, CHECK, data
