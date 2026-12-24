"""Explicit LoRa headers only. A radio preset does not identify an application."""

import numpy as np
from scipy import ndimage, signal

from airsweeper.detectors import lora

NAME = "listen_mesh"
VERSION = 1
MODES = ("lora", "meshtastic", "meshcore")


def read(iq, rate, mode):
    if mode not in MODES:
        raise ValueError("unknown mesh profile")
    if len(iq) < rate * 0.002:
        return
    power = ndimage.uniform_filter1d(abs(iq) ** 2, max(3, rate // 3000))
    floor = float(np.percentile(power, 10))
    mask = power > max(2 * floor, float(power.max()) * 1e-4)
    edges = np.flatnonzero(np.diff(np.r_[0, mask, 0])).reshape(-1, 2)
    if not edges.size:
        edges = np.array([[0, len(iq)]])
    for a, b in edges:
        if b - a < 0.001 * rate:
            continue
        options = []
        for bw in lora.BANDWIDTHS:
            if bw > rate:
                continue
            x = signal.resample_poly(iq[a:b], bw, rate).astype(np.complex64)
            if np.mean(abs(x) ** 2) < 0.4 * np.mean(abs(iq[a:b]) ** 2):
                continue
            for sf in lora.FACTORS:
                if len(x) < 20 * (1 << sf):
                    break
                part = x[: lora.LOOK_SYMBOLS * (1 << sf)]
                for samples in (part, part.conj()):
                    hit = lora._preamble(samples, bw, sf)
                    if hit and hit.header:
                        options.append(hit)
        if not options:
            continue
        best = max(options, key=lambda h: h.share)
        bw, sf = best.bandwidth_hz, best.factor
        profile = "lora"
        if best.sync == lora.MESHTASTIC_SYNC and (bw, sf) in lora.MESHTASTIC_PRESETS:
            profile = "meshtastic"
        elif (bw, sf, best.sync) == lora.MESHCORE[1:]:
            profile = "meshcore"
        if mode not in ("lora", profile):
            continue
        assert best.header is not None
        length, code, flag = best.header
        yield (
            float(a / rate),
            "LoRa explicit header parity only",
            {
                "type": "PHY header",
                "profile_hint": profile,
                "bandwidth_hz": bw,
                "factor": sf,
                "sync": best.sync,
                "coding_rate": f"4/{4 + code}",
                "payload_bytes": length,
                "payload_crc_present": flag,
                "payload_checked": False,
                "symbol_rate": bw / (1 << sf),
            },
        )
