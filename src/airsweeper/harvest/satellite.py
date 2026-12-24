"""Follow predicted downlinks without sending station details to a reader."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from tempfile import TemporaryFile

import numpy as np
from scipy.signal import resample_poly

from airsweeper import listen_space
from airsweeper.channel import Channel
from airsweeper.model import Span

RATES = {
    "sat-telemetry": 64000,
    "orbcomm": 96000,
    "lrpt": 240000,
    "iridium": 160000,
    "inmarsat-c": 96000,
}


def routes(work):
    selected = [r for r in work.requests if r.decoder.removeprefix("packet-") in RATES]
    if not selected:
        return {}
    links = None
    if manifest := os.getenv("AIRSWEEPER_PASSES"):
        source = str(work.path.parent / work.meta.file)
        links = json.loads(Path(manifest).read_bytes()).get(source)
    if links is None:
        if work.saved:
            links = []
            for cut in work.saved:
                for link in cut.get("passes", []):
                    if link not in links:
                        links.append(link)
        else:
            links = json.loads(work.path.read_bytes())["global"].get("airsweeper:passes", [])
    result = {}
    for req in selected:
        mode = req.decoder[7:]
        matches = [p for p in links if p["mode"] == mode and p["hz"] == req.tuning.centre]
        if matches:
            for p in matches:
                n = p["end"] - p["start"]
                if (
                    n <= 0
                    or p["start"] < 0
                    or len(p["doppler_hz"]) != n + 1
                    or not np.isfinite(p["doppler_hz"]).all()
                    or not str(p["norad"]).isdecimal()
                ):
                    raise ValueError("invalid satellite pass")
            keys = ("mode", "hz", "start", "end", "norad", "doppler_hz")
            result[req] = [{key: link[key] for key in keys} for link in matches]
    return result


def correct(iq, rate, curve, offset=0.0):
    """Integrate linearly interpolated Hz, preserving phase across seconds."""
    ticks = np.arange(len(curve))
    phase = 0.0
    for i in range(0, len(iq), rate):
        x = iq[i : i + rate]
        t = offset + (i + np.arange(len(x))) / rate
        cycles = phase + np.cumsum(np.interp(t, ticks, curve) / rate)
        x *= np.exp(-2j * np.pi * cycles)
        phase = cycles[-1] % 1


class Track:
    """Spool only the selected time range. Never join across a gap in retained cuts."""

    def __init__(self, link, folder):
        self.link = link
        self.folder = folder
        self.file = None
        self.last = 0
        self.first = 0
        self.rate = 0

    def feed(self, channel):
        rate = channel.rate_hz
        start = round(channel.times[0].start * rate)
        lo = max(start, self.link["start"] * rate)
        hi = min(start + len(channel.iq), self.link["end"] * rate)
        if lo >= hi or (self.rate == rate and hi <= self.last):
            return
        if self.file is not None and (self.rate != rate or lo > self.last):
            yield from self.finish()
        if self.file is None:
            self.file = TemporaryFile(dir=self.folder)  # noqa: SIM115 - spans feeds until finish
            self.rate = rate
            self.first = self.last = lo
            self.candidate = channel.candidate
            self.noise = channel.noise_power
        lo = max(lo, self.last)
        if hi > lo:
            channel.iq[lo - start : hi - start].astype("c8", copy=False).tofile(self.file)
            self.last = hi
        if hi == self.link["end"] * rate:
            yield from self.finish()

    def finish(self):
        if self.file is None:
            return
        handle, self.file = self.file, None
        with handle:
            handle.flush()
            p = self.link
            mode = p["mode"]
            rate = self.rate
            limit = len_samples = self.last - self.first
            if mode != "lrpt":
                limit = 60 * rate
            samples = np.memmap(handle, dtype="c8", mode="r+")
            for i in range(0, len_samples, limit):
                x = samples[i : i + limit]
                start = (self.first + i) / rate
                span = Span(start, start + len(x) / rate)
                correct(x, rate, p["doppler_hz"], start - p["start"])
                target = RATES[mode]
                common = math.gcd(rate, target)
                if rate != target:
                    x = resample_poly(x, target // common, rate // common)
                channel = Channel(self.candidate, target, x, (span,), self.noise)
                rows = listen_space.read(x, target, mode, centre=p["hz"], norad=p["norad"])
                yield (
                    channel,
                    [
                        (dt, check, dict(fields, predicted_norad=p["norad"]))
                        for dt, check, fields in rows
                    ],
                )
