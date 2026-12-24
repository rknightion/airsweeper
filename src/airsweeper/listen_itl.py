"""Iridium time and location signalling. No messaging or voice frames."""

import json

import numpy as np
from scipy.signal import resample_poly

CENTRE = 1626104167
ACCESS = "001100000011000011110011"
HEADER = "11" + "0" * 94


def baseband(iq, rate):
    """Keep the narrow channel away from the extractor's DC bin."""
    from math import gcd

    factor = gcd(rate, 1000000)
    x = resample_poly(iq, 1000000 // factor, rate // factor)
    phase = np.exp(2j * np.pi * np.arange(10) / 10).astype("c8")
    n = len(x) // 10 * 10
    x[:n].reshape(-1, 10)[:] *= phase
    x[n:] *= phase[: len(x) - n]
    return x


def candidates(bursts):
    for line in bursts.splitlines():
        if not line.startswith((b"RAW:", b"RWA:")):
            continue
        parts = line.split(maxsplit=9)
        if len(parts) != 10:
            continue
        word = parts[9].translate(None, b"[]<> ").decode("ascii", errors="replace")
        if len(word) < 888 or set(word) - {"0", "1"}:
            continue
        if line.startswith(b"RAW:"):
            word = "".join(b + a for a, b in zip(word[::2], word[1::2], strict=False))
        if word.startswith(ACCESS + HEADER):
            yield line + b"\n"


def frames(bursts, parser, work, run):
    # The toolkit verifies the access word and fixed header again, then
    # checks the version, plane and four PRS sequences. Reject version zero
    # and special messages for which the toolkit leaves sequences undecoded.
    data = b"".join(candidates(bursts))
    if not data:
        return
    rows = run([parser, "-e", "-p", "--filter", "IridiumSTLMessage", "-o", "json"], work, data)
    for line in rows.splitlines():
        item = json.loads(line)
        seq = item.get("msg", [])
        if (
            item.get("type") != "IridiumSTLMessage"
            or item.get("itl_version") not in (1, 2)
            or item.get("fixederrs") != 0
            or item.get("uplink") != 0
            or item.get("symbols", 0) < 444
            or item.get("error")
            or not all(k in item for k in ("plane", "sat", "mt", "timestamp"))
            or len(seq) != 3
            or not all(type(v) is int and 0 <= v < 128 for v in seq)
        ):
            continue
        fields = {k: item[k] for k in ("itl_version", "plane", "sat", "mt", "msg")}
        yield (
            float(item["timestamp"]) / 1000,
            "ITL access, header and PRS",
            dict(fields, type="iridium", variant="ITL"),
        )
