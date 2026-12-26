"""Household sensors, remote controls, tyre sensors, meters and alarms, through rtl_433.

rtl_433 (https://github.com/merbanan/rtl_433) knows some hundreds of devices. This module cuts a stream out of the
recording around the short bursts, hands it over at the rate the program expects (250 kS/s below 800 MHz, 1 MS/s above)
and sorts what comes back into six groups, by the table in data/rtl_433.toml. That table also says how many bits of
checksum each decoder checks. What a device reports never leaves this module except as content.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cache
from importlib.resources import files
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft

from airsweeper.candidates import merge_spans
from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import Candidate, Certainty, Evidence, Fact, FactValue, Span, score_count

type Event = Mapping[str, Any]

GROUPS = ("weather", "tyre", "remote", "meter", "alarm", "other")
# These devices exist only where they need no licence, and the decoders are made for them alone. Elsewhere they would
# find a remote control in every pager.
BANDS_HZ = (
    (302_000_000, 320_000_000),
    (344_000_000, 346_000_000),
    (389_000_000, 391_000_000),
    (433_000_000, 434_900_000),
    (863_000_000, 876_000_000),
    (902_000_000, 928_000_000),
)
# the srd and lora families name these more exactly
OWN = {"Wireless-MBus", "KNX-RF", "LoRaWAN", "DeltaDore-X3D", "Toyota", "Honeywell-CM921"}
# One burst can cause hundreds of checksum trials in a sliding decoder.
MEASURED_BITS, DECODED_BITS = 16, 32
WINDOWS = 8
WINDOW_S = 6.0
STRETCH_S = 1.5
PAD_S = 0.05
NARROW_HZ = 5_000  # width of the main lobe of a slow keyed carrier
ROOM_HZ = 6_000  # kept on each side of a candidate
LEAD_S = 0.6  # rtl_433 sets its level on blocks of 65,536 samples that hold only noise
NOISE = 0.01  # of full scale, about 30 dB below the lowest level that rtl_433 insists on
METER_GAIN = 4.0
HEIGHT = 0.8  # the least height of a pulse, as a share of what the strongest candidate should have
CONTENT = 50  # messages kept
RECEPTION = {
    "time",
    "mod",
    "freq",
    "freq1",
    "freq2",
    "rssi",
    "snr",
    "noise",
}  # not sent by the device


@cache
def table() -> Mapping[str, tuple[str, int]]:
    """Group and bits of checksum for every device name of rtl_433."""
    raw = tomllib.loads((files("airsweeper") / "data" / "rtl_433.toml").read_text("utf-8"))
    return {name: (group, bits) for group, names in raw.items() for name, bits in names.items()}


# The generic slicers reached these checks often enough on shuffled or noise
# controls to expect multiple chance matches in a full survey. Require the
# same sender in a second transmission in this input, never a second tuning.
_NEED_REPEAT = {
    "Acurite-01185M",
    "BM5-v2",
    "CTT-Tag",
    "Efergy-e2CT",
    "Efergy-Optical",
    "Elster-PowerMeter",
    "Elster-PowerMeter2",
    "Fineoffset-WHx080",
    "LaCrosse-TX29IT",
    "LaCrosse-TX34IT",
    "McPower-Kinetic",
    "MercedesBenz-Sprinter",
    "Moteino-RFM69",
    "Mueller-HotRod",
    "Schrader-Motorcycle",
    "TFA-Marbella",
    "Typhur-SyncGold",
}


def _sender(event: Event) -> tuple[str, str] | None:
    sender = event.get("id", event.get("uv_sensor_id"))
    if sender in (None, "") or "time" not in event:
        return None
    return event["model"], str(sender)


def _beacon(event: Event) -> bool:
    # rtl_433 elster_power_meter.c scans every bit as LEN. A type-1
    # beacon fixes LEN=40 (10 header + 30 data), FLAG and all of DST.
    return (
        event["model"] == "Elster-PowerMeter"
        and event.get("flags") == 8
        and str(event.get("dst")) == "0"
        and re.fullmatch("[0-9a-fA-F]{60}", event.get("data_raw", "")) is not None
    )


def confirmed(events: Sequence[Event]) -> list[Event]:
    """Match only checked, separate transmissions within one receiver pass."""
    spans: dict[tuple[str, str], tuple[float, float]] = {}
    keep = []
    for event in events:
        name = event["model"]
        # rtl_433 tpms_truck.c describes six wheel positions and 12 bar
        # maximum. Allow either numbering origin and the zero-pressure examples.
        if name == "Truck" and not (
            0 <= event.get("wheel", -1) <= 6 and 0 <= event.get("pressure_kPa", -1) <= 1200
        ):
            continue
        if name not in _NEED_REPEAT:
            keep.append((event, None))
            continue
        if event.get("mic") in (None, "PARITY") or event.get("encrypted") or event.get("protected"):
            continue
        if _beacon(event):
            keep.append((event, None))
            continue
        if (key := _sender(event)) is None:
            continue
        at = _start(event)
        lo, hi = spans.get(key, (at, at))
        spans[key] = min(lo, at), max(hi, at)
        keep.append((event, key))
    repeated = {key for key, (lo, hi) in spans.items() if hi - lo >= 0.001}
    return [event for event, key in keep if key is None or key in repeated]


def _read_events(
    context: Context, iq: NDArray[np.int16], height: float, centre_hz: int, rate_hz: int
) -> list[Event]:
    output = context.run_tool(
        [
            *("rtl_433", "-r", "{input}", "-s", str(rate_hz), "-F", "json"),
            # Not its "autolevel": version 25.02 measures amplitude but sets this level as power, so it ends far
            # below the noise, and noise then breaks up short pulses. Hence also 10 and not 20 times the logarithm.
            *("-Y", f"minlevel={10 * np.log10(height):.1f}", "-Y", "minsnr=5"),
            *("-M", "level", "-M", "time:rel:usec"),
        ],
        iq.tobytes(),
        # rtl_433 takes the frequency, the rate and the format from the name
        f"_{centre_hz / 1e6:.3f}M_{rate_hz // 1000}k.cs16",
        120.0,
    )
    return [
        event
        for line in output.splitlines()
        if line.startswith(b"{") and isinstance((event := json.loads(line)).get("model"), str)
    ]


class Sensors:
    name = "sensors"
    version = 5
    scope: Literal["slice"] = "slice"
    types = tuple(f"sensor-{group}" for group in GROUPS)
    needs = ("rtl_433",)
    facts: Mapping[str, Fact] = {
        "events": Fact("", 1, 100_000),
        "group": Fact(words=frozenset(GROUPS)),
        "protocol": Fact(words=frozenset(table())),
    }

    def wants(self, candidate: Candidate) -> bool:
        return (
            any(low <= candidate.centre_hz <= high for low, high in BANDS_HZ)
            and candidate.width_hz <= 400_000
            and candidate.duty < 0.7
            and candidate.longest_s < STRETCH_S
            and candidate.snr_db > 4
        )

    def examine(self, subject: SliceSubject, context: Context) -> Iterable[Evidence]:
        # The parts of one burst may be several candidates, so everything that fits in one stream goes in together.
        left = sorted(subject.candidates, key=lambda c: -c.snr_db)
        for _ in range(WINDOWS):
            if not left:
                break
            centre = left[0].centre_hz
            rate = 250_000 if centre < 800_000_000 else 1_000_000
            inside = [c for c in left if abs(c.centre_hz - centre) <= 0.4 * rate]
            left = [c for c in left if c not in inside]
            yield from self._window(subject, context, centre, min(rate, context.rate_hz), inside)

    def _window(
        self,
        subject: SliceSubject,
        context: Context,
        centre_hz: int,
        rate_hz: int,
        inside: Sequence[Candidate],
    ) -> Iterable[Evidence]:
        iq, stretches, height = _cut(subject, centre_hz, rate_hz, inside)
        if not iq.size:
            return
        rows = _read_events(context, iq, height, centre_hz, rate_hz)
        if not rows and 902_000_000 <= centre_hz <= 928_000_000:
            # The ERT-SCM slicer can miss weak pulses at the normal level.
            # Raise the whole stream without clipping or changing minlevel relative to it.
            gain = min(METER_GAIN, 32_767 / max(1, int(np.abs(iq).max())))
            louder = np.rint(iq * np.float32(gain)).astype(np.int16)
            rows = [
                event
                for event in _read_events(context, louder, height * gain, centre_hz, rate_hz)
                if event["model"] == "ERT-SCM"
            ]
        heard: dict[tuple[int, str], dict[int, list[Event]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for event in rows:
            model = event["model"]
            if model not in OWN:
                at = _start(event)
                stretch = next((s for s in reversed(stretches) if s.at <= at), stretches[0])
                owner = _owner(event, stretch.on_air.start + at - stretch.at, inside)
                heard[owner, model][stretch.turn].append(event)
        for (owner, model), turns in heard.items():
            events = max((confirmed(rows) for rows in turns.values()), key=len)
            if not events:
                continue
            if len(events) < 2 and table().get(model, ("other", 0))[1] < 8:
                continue  # one packet with no checksum: noise and other systems make those too
            yield _evidence(_whole(inside[owner], events), model, events)


@dataclass(frozen=True, slots=True)
class _Stretch:
    at: float  # where it starts in the samples for rtl_433
    on_air: Span
    turn: int


def _cut(
    subject: SliceSubject, centre_hz: int, rate_hz: int, inside: Sequence[Candidate]
) -> tuple[NDArray[np.int16], list[_Stretch], float]:
    """Samples around the bursts, for rtl_433, twice over: only what lies near the candidates, then everything.

    rtl_433 goes by the strength of its whole input, in which a 5 kHz signal drowns in 250 kHz of noise. A weak wide
    signal shows only its strongest part as a candidate, though, and needs the full width.
    Last comes the least height of a pulse, as a share of full scale: that of the noise, or less for a weak signal.
    """
    total = subject.survey.seconds
    spans = [
        Span(max(0.0, s.start - PAD_S), min(total, s.stop + PAD_S)) for c in inside for s in c.spans
    ]
    noise = np.sqrt(subject.survey.noise_density(centre_hz - 1e5, centre_hz + 1e5) * rate_hz)
    rng = np.random.default_rng(0)
    near: list[NDArray[np.complex64]] = []
    full: list[NDArray[np.complex64]] = []
    times: list[Span] = []
    share, budget = 0.0, WINDOW_S
    for span in merge_spans(spans, 0.02):
        seconds = min(span.seconds, STRETCH_S, budget)
        if seconds < 0.01:
            break
        iq = subject.tune(centre_hz, 0.9 * rate_hz, span.start, seconds, rate_hz)
        time = Span(span.start, span.start + seconds)
        on_air = [
            c for c in inside if any(s.start < time.stop and s.stop > time.start for s in c.spans)
        ]
        narrowed, kept = _narrowed(iq, centre_hz, rate_hz, on_air)
        share = max(share, kept)
        near.append(narrowed)
        full.append(iq)
        times.append(time)
        budget -= seconds
    if not times:
        return np.zeros(0, np.int16), [], NOISE
    parts: list[NDArray[np.complex64]] = []
    stretches: list[_Stretch] = []
    position = 0
    for turn, (pieces, level) in enumerate(((near, noise * np.sqrt(share)), (full, noise))):
        lead = _noise(rng, round(LEAD_S * rate_hz), level)
        parts.append(lead)
        position += lead.size
        for iq, time in zip(pieces, times, strict=True):
            stretches.append(_Stretch(position / rate_hz, time, turn))
            parts.append(iq)
            position += iq.size
    joined = np.concatenate([*parts, _noise(rng, round(PAD_S * rate_hz), noise)])
    scale = min(NOISE / max(float(noise), 1e-9), 0.7 / float(np.abs(joined).max()))
    # against the noise of the whole stream
    strongest = max(10 ** (c.snr_db / 10) * c.width_hz / rate_hz for c in inside)
    height = float(noise) * scale * min(1.0, HEIGHT * float(np.sqrt(strongest)))
    samples = np.rint(joined.view(np.float32) * (scale * 32_767)).astype(np.int16)
    return samples, stretches, height


def _narrowed(
    iq: NDArray[np.complex64], centre_hz: int, rate_hz: int, on_air: Sequence[Candidate]
) -> tuple[NDArray[np.complex64], float]:
    """Keep only the frequencies around the candidates, and say what share of all that is."""
    size = fft.next_fast_len(iq.size)
    offsets = np.fft.fftfreq(size, 1 / rate_hz)
    strongest = max(on_air, key=lambda c: c.snr_db, default=None)
    if (
        strongest
        and strongest.width_hz <= NARROW_HZ
        and max(c.high_hz for c in on_air) - min(c.low_hz for c in on_air) <= 2 * NARROW_HZ
    ):
        # Smooth a lone narrow carrier over 40 µs. A sharp cut rings at
        # each pulse edge and the usual extra room lets noise split pulses.
        # The second pass still has the full width for faster signals.
        carrier = strongest.centre_hz - centre_hz
        gain = np.exp(-0.5 * (2 * np.pi * 40e-6 * (offsets - carrier)) ** 2)
        narrow = fft.ifft(fft.fft(iq, size) * gain)[: iq.size]
        return narrow.astype(np.complex64), float(np.mean(gain**2))
    keep = np.zeros(size, bool)
    bands: list[list[float]] = []
    for c in sorted(on_air, key=lambda c: c.low_hz):
        room = max(0.6 * c.width_hz, ROOM_HZ)
        low, high = c.low_hz - centre_hz - room, c.high_hz - centre_hz + room
        # the two tones of one FSK signal are often two candidates, and what lies between them belongs to it
        if bands and low - bands[-1][1] < 40_000:
            bands[-1][1] = max(bands[-1][1], high)
        else:
            bands.append([low, high])
    for low, high in bands:
        keep |= (offsets >= low) & (offsets <= high)
    spectrum = fft.fft(iq, size) * keep
    return fft.ifft(spectrum)[: iq.size].astype(np.complex64), float(keep.mean())


def _noise(rng: np.random.Generator, count: int, rms: float) -> NDArray[np.complex64]:
    pairs = rng.standard_normal((count, 2), np.float32) * np.float32(rms / np.sqrt(2))
    return pairs.view(np.complex64)[:, 0]


def _start(event: Event) -> float:
    found = re.fullmatch(r"@?([0-9.]+)s?", str(event.get("time", "")))
    return float(found.group(1)) if found else 0.0


def _tones(event: Event) -> list[float]:
    """The frequency of an on-off keyed packet, or the two of an FSK one, in Hz."""
    return [float(event[k]) * 1e6 for k in ("freq", "freq1", "freq2") if k in event]


def _owner(event: Event, when: float, inside: Sequence[Candidate]) -> int:
    """The candidate that an event came from: on air at the time, and nearest in frequency."""
    tones = _tones(event)
    hz = float(np.mean(tones)) if tones else float(inside[0].centre_hz)

    def distance(index: int) -> tuple[bool, float, float]:
        c = inside[index]
        # rtl_433 gives the time at which a packet started or ended, to within a block
        away = min((max(s.start - when, when - s.stop, 0.0) for s in c.spans), default=9.0)
        outside = max(c.low_hz - hz, hz - c.high_hz, 0.0)
        return away > 0.3, outside, -c.width_hz

    return min(range(len(inside)), key=distance)


def _whole(candidate: Candidate, events: Sequence[Event]) -> Candidate:
    """A new candidate over both tones when the search found only one of them."""
    pairs = [pair for e in events if len(pair := _tones(e)) == 2]
    if not pairs:
        return candidate
    low, high = np.median(np.sort(pairs, axis=1), axis=0).tolist()
    if candidate.low_hz <= (low + high) / 2 <= candidate.high_hz:
        return candidate
    low_hz, high_hz = min(candidate.low_hz, round(low)), max(candidate.high_hz, round(high))
    return replace(
        candidate, id=-1, low_hz=low_hz, high_hz=high_hz, centre_hz=(low_hz + high_hz) // 2
    )


def _evidence(candidate: Candidate, model: str, events: Sequence[Event]) -> Evidence:
    group, bits = table().get(model, ("other", 0))
    # Some decoders check more on one variant than on another, and say so in "mic". A packet that comes again unchanged
    # proves nothing new: a stray one that passes once passes every time.
    checked = len(
        {
            json.dumps({k: v for k, v in e.items() if k not in RECEPTION}, sort_keys=True)
            for e in events
            if e.get("mic") not in (None, "PARITY")
        }
    )
    level = Certainty.LIKELY
    if bits >= 8 and bits * checked >= MEASURED_BITS:
        level = Certainty.DECODED if bits * checked >= DECODED_BITS else Certainty.MEASURED
    facts: dict[str, FactValue] = {"events": len(events), "group": group, "carries": "data"}
    if model in table():
        facts["protocol"] = model
    return Evidence(
        f"sensor-{group}",
        level,
        score_count(len(events), 1),
        facts,
        candidate=candidate,
        covers=(candidate.low_hz, candidate.high_hz)
        if candidate.width_hz <= 2 * NARROW_HZ
        else None,
        content=tuple(json.dumps(e, sort_keys=True) for e in events[:CONTENT]),
    )


DETECTORS = (Sensors(),)
