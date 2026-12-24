"""MPT 1327 (1997), sections 3.2 and 5.1 to 5.8. Checked words in a single cut."""

import re
from collections.abc import Iterator

import numpy as np
from scipy import signal

from airsweeper.detectors.trunking import _mpt_passes

NAME = "mpt"
VERSION = 2
MODES = ("mpt",)
ALOHA = ("ALH", "ALHS", "ALHD", "ALHE", "ALHR", "ALHX", "ALHF", "reserved")
ACK = ("ACK", "ACKI", "ACKQ", "ACKX", "ACKV", "ACKE", "ACKT", "ACKB")
MISC = ("MARK", "MAINT", "CLEAR", "MOVE", "BCAST", "reserved", "reserved", "reserved")
REQUEST = ("RQS", "spare", "RQX", "RQT", "RQE", "RQR", "RQQ", "RQC")
AHOY = ("AHY", "spare", "AHYX", "reserved", "reserved", "AHYP", "AHYQ", "AHYC")


def mpt_word(word: int, traffic: bool) -> dict | None:
    if not 0 <= word < 1 << 64 or not _mpt_passes(word):
        return None
    d = word >> 16
    row = {
        "frame_hex": word.to_bytes(8, "big").hex(),
        "layout": "48 information bits, BCH15 and even parity",
        "variant": "traffic" if traffic else "control",
    }
    if d >> 47 == 0:
        row.update(type="data", data=d & ((1 << 47) - 1))
    elif d >> 26 & 1 == 0:
        row.update(
            type="GTC",
            prefix=d >> 40 & 127,
            ident1=d >> 27 & 8191,
            data_call=bool(d >> 25 & 1),
            channel=d >> 15 & 1023,
            ident2=d >> 2 & 8191,
            n=d & 3,
        )
    else:
        category = d >> 23 & 7
        row.update(type="address", parameters=d >> 27 & 0xFFFFF, category=category)
        if category == 0:
            row.update(
                type=("aloha", "acknowledgement", "request or ahoy", "miscellaneous")[d >> 21 & 3],
                function=d >> 18 & 7,
                arguments=d & 0x3FFFF,
            )
            kind = d >> 21 & 3
            fn = d >> 18 & 7
            if kind in (0, 1, 2):
                row.update(prefix=d >> 40 & 127, ident1=d >> 27 & 8191)
            if kind == 0:
                row.update(
                    message=ALOHA[fn],
                    channel_low=d >> 14 & 15,
                    wait=d >> 11 & 7,
                    reserved=d >> 9 & 3,
                    qualifier_bits=d >> 4 & 31,
                    n=d & 15,
                )
            elif kind == 1:
                row.update(message=ACK[fn], ident2=d >> 5 & 8191, qualifier=d >> 4 & 1, n=d & 15)
            elif kind == 2:
                # Direction is not part of a single isolated word.
                row.update(request=REQUEST[fn], ahoy=AHOY[fn])
            else:
                row.update(message=MISC[fn])
                if fn == 0:
                    row.update(
                        channel_low=d >> 43 & 15,
                        marker_a=d >> 42 & 1,
                        system=d >> 27 & 32767,
                        marker_b=d & 0x3FFFF,
                    )
        else:
            if category in (1, 2, 5):
                row.update(kind=d >> 22 & 1, body=d & 0x3FFFFF)
                if category == 5:
                    if d >> 22 & 1:
                        row.update(task=d >> 21 & 1)
                    else:
                        row.update(job=d >> 18 & 15)
            row["arguments"] = d & 0x7FFFFF
    return row


def mpt(iq: np.ndarray, fs: int) -> Iterator[tuple[float, dict]]:
    if len(iq) < fs / 16:
        return
    z = signal.resample_poly(iq, 12000, fs)
    fm = np.angle(z[1:] * z[:-1].conj())
    fm -= fm.mean()
    t = np.arange(10) / 12000
    one, zero = [
        abs(np.convolve(fm, np.exp(2j * np.pi * f * t).astype("c8"), "same")) for f in (1200, 1800)
    ]
    hard = (one > zero).astype("u1")
    sync = np.unpackbits(np.array([0xC4, 0xD7], "u1"))
    hits = []
    for phase in range(10):
        bits = hard[phase::10].tobytes()
        for traffic, pat in ((False, sync), (True, 1 - sync)):
            for match in re.finditer(pat.tobytes(), bits):
                i = match.start() * 10 + phase
                if i + 790 >= len(hard):
                    continue
                word = int.from_bytes(np.packbits(hard[i + 160 : i + 800 : 10]), "big")
                row = mpt_word(word, traffic)
                if row:
                    if not traffic and i >= 480:
                        previous = int.from_bytes(np.packbits(hard[i - 480 : i + 160 : 10]), "big")
                        if (
                            previous >> 63 == 0
                            and (previous >> 16 & 65535) == 0xAAAA
                            and _mpt_passes(previous)
                        ):
                            row.update(
                                control_system=previous >> 48, system_word_hex=f"{previous:016x}"
                            )
                    conf = float(np.mean(abs(one[i : i + 800 : 10] - zero[i : i + 800 : 10])))
                    hits.append((i, conf, row))
    hits.sort(key=lambda v: v[0])
    last = -10
    for j, (i, _, _) in enumerate(hits):
        if i - last < 10:
            continue
        last = i
        at, _, result = max((v for v in hits[j : j + 10] if v[0] < i + 10), key=lambda v: v[1])
        yield at / 12000, result


def read(iq, rate, mode="mpt"):
    """One owning window per sync, with room for both words either side."""
    if mode not in MODES or rate <= 0:
        raise ValueError("expected mpt and positive sample rate")
    for start in range(0, len(iq), 4 * rate):
        before = min(start, rate // 2)
        for when, item in mpt(iq[start - before : start + 6 * rate], rate):
            if before / rate <= when < 4 + before / rate:
                yield when + (start - before) / rate, "MPT BCH and parity", item
