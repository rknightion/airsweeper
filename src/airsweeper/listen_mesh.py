"""Explicit LoRa headers and CRC-checked frames. A radio preset does not identify an application."""

import numpy as np
from scipy import ndimage, signal

from airsweeper import lora_body
from airsweeper.detectors import lora

NAME = "listen_mesh"
VERSION = 3
MODES = ("lora", "lorawan", "meshtastic", "meshcore")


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
                        options.append((hit, samples is not part))
        if not options:
            continue
        best, inverted = max(options, key=lambda pair: pair[0].share)
        bw, sf = best.bandwidth_hz, best.factor
        profile = "lora"
        if best.sync == lora.MESHTASTIC_SYNC and (bw, sf) in lora.MESHTASTIC_PRESETS:
            profile = "meshtastic"
        elif (bw, sf, best.sync) == lora.MESHCORE[1:]:
            profile = "meshcore"
        elif best.sync == lora.LORAWAN_SYNC:
            profile = "lorawan"
        if mode not in ("lora", profile):
            continue
        assert best.header is not None
        length, code, flag = best.header
        chips = signal.resample_poly(
            iq[a : min(len(iq), b + round(rate / bw * 4))], 2 * bw, rate
        ).astype(np.complex64)
        body = lora_body.payload(chips.conj() if inverted else chips, best)
        info = lora_body.public(body, best.sync) if body is not None else {}
        if mode == "lorawan" and info.get("network") != "lorawan":
            continue
        yield (
            float(a / rate),
            "LoRa PHY CRC-16" if body is not None else "LoRa explicit header parity only",
            {
                "type": "PHY frame" if body is not None else "PHY header",
                **info,
                "profile_hint": profile,
                "bandwidth_hz": bw,
                "factor": sf,
                "sync": best.sync,
                "coding_rate": f"4/{4 + code}",
                "payload_bytes": length,
                "payload_crc_present": flag,
                "payload_checked": body is not None,
                "symbol_rate": bw / (1 << sf),
            },
        )
