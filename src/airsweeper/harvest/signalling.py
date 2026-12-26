"""Observation-only readers. No payload, calls or device data."""

from dataclasses import asdict

import numpy as np

from airsweeper import dvbt, gen2, keying
from airsweeper.channel import Channel

from . import events

MODULES = {"dvbt-tps": dvbt, "gen2-query": gen2, "carrier-keying": keying}


class KeyHistory:
    """Keep three minutes of millisecond levels per tuning, never raw IQ."""

    def __init__(self):
        self.end = 0
        self.values = np.empty(0, np.float32)

    def append(self, channel: Channel):
        first = round(channel.times[0].start * 1000)
        if first > self.end or first < self.end - len(self.values):
            self.values = np.empty(0, np.float32)
        elif first < self.end:
            self.values = self.values[: first - self.end]
        stride = channel.rate_hz // 1000
        n = len(channel.envelope) // stride
        data = channel.envelope[: n * stride].reshape(n, stride).mean(axis=1)
        self.values = np.concatenate([self.values, data])[-180000:]
        self.end = first + n
        return self.values


def measure(name: str, channel: Channel, history: KeyHistory | None) -> tuple[dict, int]:
    """Return only measured fields and the number passing an in-signal check."""
    rate = channel.rate_hz
    if name == "gen2-query":
        if rate < 2_000_000:
            return {"insufficient_rate": True}, 0
        hits = gen2.queries(channel.iq, rate)
        return {"queries": len(hits)}, len(hits)
    if name == "carrier-keying":
        fast = keying.read(channel.envelope, rate)
        if history is None:
            raise ValueError("missing carrier history")
        levels = history.append(channel)
        slow = keying.read(levels, 1000, slow=True)
        return {"fast": asdict(fast), "slow": asdict(slow), "slow_window_ms": len(levels)}, 0
    if name != "dvbt-tps":
        raise ValueError("unknown signalling reader")
    if rate < 8_000_000:
        return {"insufficient_rate": True}, 0
    for mode in ("8k", "2k"):
        for guard in (32, 16, 8, 4):
            result = dvbt.read(channel.iq[: rate // 4], rate, mode, guard)
            if result:
                return asdict(result), result.blocks
    return {"blocks": 0}, 0


def observation(
    meta, channel: Channel, name: str, history: KeyHistory | None
) -> tuple[events.Event, int]:
    facts, count = measure(name, channel, history)
    kind = {"gen2-query": "gen2", "dvbt-tps": "dvb-t"}[name] if count else "unknown"
    item = events.stamp(meta, channel, kind, name)
    item.update(
        timing="window",
        event_index=name,  # Distinguish simultaneous unknown observations at the same offset.
        duration_s=channel.seconds,
        facts=facts,
        measurements=[
            {"name": "sample_rate", "unit": "Hz", "value": channel.rate_hz},
            {"name": "peak", "unit": "dB", "value": float(channel.candidate.peak_db)},
        ],
        classification="checked" if count else "measured",
        peak_db=channel.candidate.peak_db,
        rate_hz=channel.rate_hz,
    )
    if name == "dvbt-tps":
        item["metadata_only"] = True
    return ("observations", item), count
