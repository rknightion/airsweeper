"""Low-power devices found with our own code: wireless M-Bus, Z-Wave, X3D, Sigfox, and devices known by their pulses.

Wireless M-Bus: EN 13757-4 as set out in Texas Instruments SWRA234 (modes S and T: chip rates with their tolerances,
sync words, blocks, CRC) and SWRA522 (mode C sync words); the 3-of-6 table and frame format B were checked against the
decoder in rtl_433. Z-Wave: ITU-T G.9959 (01/2015), clauses 7.1.2, 7.1.3 and 8.1.3. Sigfox: rates and modulation from
draft-zuniga-lpwan-sigfox-system-description, frame types from the renard project. Delta Dore X3D: the maker publishes
nothing, so the frame is as the notes in rtl_433 (deltadore_x3d.c) describe it, and the whitening is the CCITT one of NXP
AN5070, clause 5.2. Smart meter Zigbee: Zigbee specification 05-3474-23, annex D.12 (channels, rate, start of a frame).
Its contents are encrypted and are not looked at. The last two types, and "data", have no standard: they are told by
symbol rate, levels, and packets that come again unchanged.
RAMSES II uses the Evohome protocol wiki and the header flags in evofw3 message.c. Toyota-type TPMS uses
the published rtl_433 protocol description for Pacific PMV-C210. Si443x follows Silicon Labs AN440 and RadioHead
RH_RF22. The unnamed telemetry format is empirical, with CRC-8/MAXIM-DOW from the RevEng catalogue.
E9CA uses the CC1101 packet format with a repeated sync word.
CC1101 framing follows the TI datasheet and design note DN509. The 2.4 kBd paired format
is empirical. Mode N format B follows EN 13757-4. The paired 19.2 kBd format uses CRC-16/IBM-3740 from the RevEng catalogue.
The 23 kBd hopping format has Si443x sync and CRC-16/ARC. The V.23 tones follow ITU-T V.23 and the
serial frame uses CRC-16/KERMIT. Both reflected CRCs follow the RevEng catalogue. The 2400 baud
meter format follows EN 13757-4 format A with mode N sync. These layouts identify no product.
"""

from __future__ import annotations

import itertools
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from scipy import fft, ndimage, signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context, SliceSubject
from airsweeper.model import (
    Candidate,
    Certainty,
    Evidence,
    Fact,
    FactValue,
    Span,
    overlap_s,
    score_count,
    score_db,
)

type Floats = NDArray[np.floating]
type Bits = NDArray[np.uint8]

BURSTS = 12  # looked at in one channel, the longest first
BURST_S = 0.5  # of each
SLOW_S = 1.1  # even a maximum-length format A frame fits at 2400 baud
GAP_HZ = 150_000  # between the two tones of one signal: those of X3D are 160 kHz apart
TRACK = 32  # symbols over which the clock is averaged
TWO_LEVEL = 0.36  # most spread of the distance from the middle, as a share of it, for two levels


# Symbols from a frequency track


@dataclass(frozen=True, slots=True)
class _Rate:
    baud: float
    line_db: float


def _box(values: Floats, length: float) -> Floats:
    """Mean over a window of any length, also a broken number of samples."""
    total = np.concatenate([[0.0], np.cumsum(values, dtype=np.float64)])
    at = np.arange(values.size) + 0.5
    grid = np.arange(total.size)
    return (
        np.interp(at + length / 2, grid, total) - np.interp(at - length / 2, grid, total)
    ) / length


def _rate(track: Floats, rate_hz: float, low: float, high: float) -> _Rate:
    """Symbol rate from the regular spacing of the changes in a track that was smoothed."""
    step = max(1, round(rate_hz / high / 4))
    change = (track[2 * step :] - track[: -2 * step]) ** 2
    change = change - change.mean()
    size = fft.next_fast_len(max(4096, 2 * change.size))
    power = np.abs(fft.rfft(change * np.hanning(change.size), size)) ** 2
    hz = rate_hz / size
    a, b = max(1, int(low / hz)), min(power.size, int(high / hz) + 2)
    if b - a < 8:
        return _Rate(low, 0.0)
    band = power[a:b]
    near = max(400, 4 * int(size / change.size))
    line = band.max()
    # changes that fall on a grid also give lines at two and three times the rate
    strong = np.flatnonzero(band > line / 3)
    if not strong.size:  # constant frequency, no symbol clock
        return _Rate(low, 0.0)
    top = int(strong[0])
    top += int(np.argmax(band[top : top + 3 * max(1, size // change.size)]))
    around = power[max(1, a + top - near) : a + top + near]
    return _Rate((a + top) * hz, 10 * float(np.log10(band[top] / (np.median(around) + 1e-30))))


def _packet_period(track: Floats, nominal: float, tolerance: float) -> float:
    """Fit one clock from tone changes before trying any checksum."""
    # Squaring makes both directions of a transition add at the symbol rate.
    # Keep about eight samples per symbol, even on a wide channel.
    step = max(1, int(nominal / 8))
    delay = max(1, round(nominal / 2))
    edges = (track[delay::step] - track[:-delay:step]) ** 2
    if not edges.size or nominal <= 2:
        return nominal
    size = fft.next_fast_len(8 * edges.size)
    spectrum = np.abs(fft.rfft(edges - edges.mean(), size))
    centre = size * step / nominal
    low = max(1, round(centre * (1 - tolerance)))
    high = min(spectrum.size - 2, round(centre * (1 + tolerance)))
    if low > high:
        return nominal
    peak = low + int(np.argmax(spectrum[low : high + 1]))
    left, top, right = spectrum[peak - 1 : peak + 2]
    if top == 0:
        return nominal
    # Interpolate the peak so that bin rounding does not accumulate over a long packet.
    shift = 0.5 * (right - left) / (2 * top - left - right) if top > max(left, right) else 0.0
    ratio = np.clip((peak + shift) / centre, 1 - tolerance, 1 + tolerance)
    return float(nominal / ratio)


def _symbols(track: Floats, rate_hz: float, baud: float) -> Floats:
    """The track averaged over each symbol. The clock follows the energy of the averaged track."""
    length = rate_hz / baud
    smooth = _box(track, length)
    middle = float(np.mean(np.percentile(smooth, [10, 90])))
    n = np.arange(track.size)
    beat = (smooth - middle) ** 2 * np.exp(-2j * np.pi * ((n / length) % 1.0))
    window = min(track.size, round(TRACK * length))
    slow = ndimage.uniform_filter1d(beat.real, window) + 1j * ndimage.uniform_filter1d(
        beat.imag, window
    )
    clock = n / length + np.unwrap(np.angle(slow)) / (2 * np.pi)
    clock = np.maximum.accumulate(clock)
    ticks = np.arange(np.ceil(clock[0]), np.floor(clock[-1]) + 1)
    return np.interp(np.interp(ticks, clock, n), n, smooth)


def _middle(values: Floats) -> float:
    middle = float(values.mean())
    previous = 0
    for _ in range(3):
        above = values > middle
        count = np.count_nonzero(above)
        # With a scalar threshold, unchanged counts imply identical groups.
        if not count or count == values.size or count == previous:
            break
        previous = count
        middle = float(values[above].mean() + values[~above].mean()) / 2
    return middle


@dataclass(frozen=True, slots=True)
class _Burst:
    """A stretch on air with steady strength."""

    iq: NDArray[np.complex64]
    track: Floats  # frequency in Hz, without the wild values
    seconds: float
    start_s: float
    lead_s: float = 0.0


def _bursts(
    subject: Channel,
    *,
    slow: bool = False,
    limit_s: float = SLOW_S,
    background: bool = False,
    pad_s: float = 0.00015,
    maximum: int | None = BURSTS,
) -> list[_Burst]:
    """The longest stretches on air whose envelope is steady enough for frequency modulation."""
    rate = subject.rate_hz
    if subject.seconds < 0.002:
        return []
    out = []
    runs: list[tuple[int, int, float, slice]] = []
    # Channel.active goes by the 98th percentile, which a meter that sends for 10 ms in a second never reaches.
    # A fade of a few milliseconds can split a slow frame into pieces.
    smooth, gap = (0.005, 0.005) if slow else (0.0005, 0.0003)
    if background and not slow:
        smooth, gap = 0.001, 0.003
    power = ndimage.uniform_filter1d(subject.envelope**2, max(4, round(smooth * rate)))
    top = float(np.partition(power, -max(1, round(0.002 * rate)))[-max(1, round(0.002 * rate))])
    if top < (1.4 if background else 2.5) * subject.noise_power:
        return []
    threshold = subject.noise_power + 0.35 * (top - subject.noise_power)
    if background:
        # A nearer transmitter can be louder than either tone. Measure the
        # quiet background instead, unless the burst fills the whole cut.
        floor = float(np.percentile(power[:: max(1, round(rate / 2000))], 5))
        threshold = min(threshold, 1.4 * max(floor, subject.noise_power))
    active = power > threshold
    for piece, time in zip(subject.pieces, subject.times, strict=True):
        on = active[piece].view(np.int8)
        edges = np.flatnonzero(np.diff(np.concatenate([[0], on, [0]]))).reshape(-1, 2)
        for a, b in (edges + piece.start).tolist():
            if runs and runs[-1][3] == piece and a - runs[-1][1] < gap * rate:
                runs[-1] = (runs[-1][0], b, runs[-1][2], piece)
            else:
                runs.append((a, b, time.start + (a - piece.start) / rate, piece))
    runs.sort(key=lambda r: r[0] - r[1])
    pad = round(pad_s * rate)
    for a, b, start, piece in runs[:maximum]:
        whole = (b - a) / rate
        if whole < 0.001:
            break
        if maximum is not None:
            b = min(b, a + round((limit_s if slow else BURST_S) * rate))
        envelope = subject.envelope[a:b]
        if not background and envelope.std() > 0.5 * envelope.mean():
            continue
        track = subject.phase_step_hz[a : b - 1].astype(np.float64)
        # Long keyed carriers can spend less than 5% of their time in modulation.
        low, high = np.percentile(track, [5, 95] if maximum is not None else [0.1, 99.9])
        out.append(
            _Burst(
                subject.iq[max(piece.start, a - pad) : min(piece.stop, b + pad)],
                np.clip(track, 1.5 * low - 0.5 * high, 1.5 * high - 0.5 * low),
                whole,
                start,
                min(a - piece.start, pad) / rate,
            )
        )
    return out


def _pack(bits: Bits) -> bytes:
    return np.packbits(bits[: bits.size // 8 * 8]).tobytes()


def _bits(pattern: str) -> Bits:
    return np.array([int(c) for c in pattern], np.uint8)


def _find(bits: Bits, pattern: Bits, errors: int) -> list[int]:
    """Where the bits after each place that matches the pattern start."""
    if bits.size < pattern.size:
        return []
    score = np.correlate(bits * 2.0 - 1.0, pattern * 2.0 - 1.0, "valid")
    return (np.flatnonzero(score >= pattern.size - 2 * errors - 0.5) + pattern.size).tolist()


@cache
def _crc_table(polynomial: int) -> tuple[int, ...]:
    out = []
    for value in range(256):
        value <<= 8
        for _ in range(8):
            value = (value << 1 ^ polynomial if value & 0x8000 else value << 1) & 0xFFFF
        out.append(value)
    return tuple(out)


def _crc(data: bytes, polynomial: int, start: int) -> int:
    table = _crc_table(polynomial)
    for byte in data:
        start = (start << 8 & 0xFFFF) ^ table[start >> 8 ^ byte]
    return start


# Frames with a checksum


@dataclass(frozen=True, slots=True)
class _Frame:
    type: str
    mode: str
    checked: bool  # the checksum is right
    encrypted: bool | None = None
    message: str | None = None
    size: int | None = None
    sequence: int | None = None
    blocks: int | None = None
    good_blocks: int | None = None
    layout: str = ""
    wire: bytes = field(default=b"", repr=False, compare=False)
    # Start of the matched prefix in the slicing clock.
    onset: int = field(default=0, compare=False)
    plain: bool = False  # its start is so long that one frame is enough to be measured


@dataclass(frozen=True, slots=True)
class _Mode:
    name: str
    type: str
    baud: float
    tolerance: float
    widths_hz: tuple[float, float]


PACKETS = (
    "ramses2",
    "toyota-tpms",
    "si443x",
    "telemetry-crc8",
    "e9ca",
    "paired-fsk",
    "paired-2400",
    "cc-76800",
    "fsk-2504",
    "mbus-n-b",
    "fhss-23000",
    "mbus-2400",
    "v23-kermit",
)
R2 = _Mode("R2", "zwave", 40_000, 0.01, (40_000, 170_000))
MODES = (
    _Mode("E9CA", "e9ca", 10_000, 0.01, (30_000, 110_000)),
    _Mode("Paired", "paired-fsk", 19_200, 0.01, (65_000, 145_000)),
    _Mode("Sum8", "paired-2400", 2400, 0.01, (112_000, 175_000)),
    _Mode("Pattern", "fsk-2504", 100_000, 0.01, (70_000, 245_000)),
    _Mode("CC", "cc-76800", 76_800, 0.01, (60_000, 245_000)),
    _Mode("NB", "mbus-n-b", 2400, 0.01, (4_000, 26_000)),
    _Mode("NB", "mbus-n-b", 4800, 0.01, (4_000, 26_000)),
    _Mode("Hopper", "fhss-23000", 23_000, 0.01, (22_000, 110_000)),
    _Mode("N", "mbus-2400", 2400, 0.01, (4_000, 26_000)),
    _Mode("V.23", "v23-kermit", 1200, 0.01, (3_000, 20_000)),
    _Mode("RAMSES", "ramses2", 38_400, 0.01, (65_000, 270_000)),
    _Mode("Toyota", "toyota-tpms", 19_230, 0.01, (45_000, 180_000)),
    _Mode("Toyota", "toyota-tpms", 20_000, 0.01, (45_000, 180_000)),
    _Mode("Si443x", "si443x", 9600, 0.01, (55_000, 170_000)),
    _Mode("Si443x", "si443x", 4800, 0.01, (55_000, 170_000)),
    _Mode("Telemetry", "telemetry-crc8", 2420.25, 0.01, (45_000, 140_000)),
    _Mode("T/C", "wmbus", 100_000, 0.12, (60_000, 400_000)),
    _Mode("S", "wmbus", 32_768, 0.03, (60_000, 300_000)),
    _Mode("R3", "zwave", 100_000, 0.01, (70_000, 260_000)),
    R2,
    _Mode("R1", "zwave", 19_200, 0.01, (35_000, 150_000)),
    _Mode("X3D", "x3d", 40_000, 0.01, (120_000, 400_000)),
    _Mode("Zigbee", "zigbee-subghz", 100_000, 0.01, (70_000, 300_000)),
)

NIBBLES = np.full(64, 255, np.uint8)
NIBBLES[[22, 13, 14, 11, 28, 25, 26, 19, 44, 37, 38, 35, 52, 49, 50, 41]] = np.arange(16)
SYNC_TC = _bits("010101010000111101")
SYNC_S = _bits("01010101000111011010010110")
SYNC_CA = _bits(f"{0x54CD:016b}")
SYNC_CB = _bits(f"{0x543D:016b}")
SYNC_ZWAVE = _bits("01010101" * 4 + "11110000")
SYNC_X3D = _bits(f"{0xAA8169967E:040b}")
X3D_MESSAGES = ("sensor", "standard", "setup", "beacon")
X3D_LONGEST = 64
# the end of the preamble, the start marker, then a header that always says: one rate, short checksum, whitened,
# and a length below 128
SYNC_ZIGBEE = _bits("01" * 12 + f"{0x904E:016b}" + "000110000")
ZIGBEE_CHANNELS = (
    (863_250_000, 63),
    (915_350_000, 27),
)  # first channel and how many, 200 kHz apart
ZIGBEE_OFF_HZ = 25_000  # the other plan with this frame lies 50 kHz beside this one


def _mbus_good(data: bytes) -> bool:
    return _crc(data[:-2], 0x3D65, 0) ^ 0xFFFF == data[-2] << 8 | data[-1]


def _format_b_good(data: bytes) -> bool:
    """EN 13757-4 counts both CRCs in L and excludes the length byte itself."""
    if len(data) < 13 or len(data) != data[0] + 1:
        return False
    if len(data) <= 128:
        return _mbus_good(data)
    # The first 126 bytes are followed by their CRC. A further block
    # needs at least one data byte and a separate two-byte CRC.
    return len(data) >= 131 and _mbus_good(data[:128]) and _mbus_good(data[128:])


def _mbus(data: bytes, mode: str, layout: str) -> _Frame | None:
    """Check a frame that starts at its length byte. Format A has a CRC for each block, B one for up to 128 bytes."""
    if len(data) < 12 or data[0] < 10:
        return None
    length = data[0]
    if layout == "B":
        size = min(length + 1, 128)
        good = _format_b_good(data[: length + 1])
        body = data[10 : size - 2]
    else:
        good = _mbus_good(data[:12])
        second = data[12 : 12 + min(length - 9, 16) + 2]
        body = second[:-2] if len(second) > 2 and _mbus_good(second) else b""
    encrypted = None
    # the short and the long header of the transport layer hold the security mode
    for control, at in ((0x7A, 4), (0x72, 12)):
        if good and len(body) > at and body[0] == control:
            encrypted = body[at] & 0x1F != 0
    return _Frame("wmbus", mode, good, encrypted, layout=layout, wire=data if good else b"")


def _sync_ends(bits: Bits, sync: Bits) -> Iterator[int]:
    """Exact sync in unpacked chips, including overlapping matches."""
    data, prefix = bits.tobytes(), sync.tobytes()
    start = 0
    while (at := data.find(prefix, start)) >= 0:
        yield at + len(prefix)
        start = at + 1


def _mbus_tc(bits: Bits) -> Iterator[_Frame]:
    for at in _sync_ends(bits, SYNC_TC):
        rest = bits[at : at + 8 * 300]
        for word, layout in ((SYNC_CA, "A"), (SYNC_CB, "B")):
            if np.array_equal(rest[:16], word) and (f := _mbus(_pack(rest[16:]), "C", layout)):
                yield replace(f, onset=at - len(SYNC_TC))
        # 12 chips a byte; stop at the first group that is not three out of six
        groups = rest[: rest.size // 12 * 12].reshape(-1, 6)
        nibbles = NIBBLES[groups @ np.array([32, 16, 8, 4, 2, 1], np.uint8)]
        wrong = np.flatnonzero(nibbles > 15)
        nibbles = nibbles[: int(wrong[0]) // 2 * 2 if wrong.size else nibbles.size]
        if f := _mbus((nibbles[::2] << 4 | nibbles[1::2]).astype(np.uint8).tobytes(), "T", "A"):
            yield replace(f, onset=at - len(SYNC_TC))


def _mbus_s(bits: Bits) -> Iterator[_Frame]:
    for at in _sync_ends(bits, SYNC_S):
        halves = bits[at : at + 16 * 300]
        halves = halves[: halves.size // 2 * 2].reshape(-1, 2)
        wrong = np.flatnonzero(halves[:, 0] == halves[:, 1])
        data = halves[: int(wrong[0]) if wrong.size else halves.shape[0], 1]
        if f := _mbus(_pack(data), "S", "A"):
            yield replace(f, onset=at - len(SYNC_S))


def _zwave_frame(bits: Bits, mode: str) -> tuple[_Frame, bytes] | None:
    longest = 170 if mode == "R3" else 64
    data = _pack(bits[: 8 * longest])
    if len(data) < 10 or not 10 <= data[7] <= longest:
        return None
    frame = data[: data[7]]
    if len(frame) < data[7]:
        good = False
    elif mode == "R3":
        good = _crc(frame[:-2], 0x1021, 0x1D0F) == frame[-2] << 8 | frame[-1]
    else:
        total = 0xFF
        for byte in frame:
            total ^= byte
        good = total == 0
    return _Frame("zwave", mode, good, wire=frame if good else b""), frame


def _zwave(bits: Bits, mode: str) -> Iterator[_Frame]:
    for at in _find(bits, SYNC_ZWAVE, 1):
        if result := _zwave_frame(bits[at:], mode):
            yield replace(result[0], onset=at - len(SYNC_ZWAVE))


def _r2_retry(burst: _Burst, rate: int) -> _Frame | None:
    """Fit both preamble lines, then compare levels half a symbol apart.

    The alternating G.9959 preamble puts lines 20 kHz either side of the centre.
    Two timing votes must agree on a checked frame. These are still just one
    transmission for the two-frame rule.
    """
    if rate < 125_000 or not 0.0035 <= burst.seconds <= 0.018:
        return None
    n = round(rate * 0.0005)
    if burst.iq.size < 4 * n:
        return None
    power = abs(fft.fft(burst.iq[: 4 * n].reshape(4, n), axis=1)) ** 2
    bins = np.arange(-6, 7)
    paired = np.minimum(power[:, bins - 10], power[:, bins + 10]).mean(axis=0)
    if paired.max() <= 8 * np.median(power):
        return None
    offset = bins[paired.argmax()] * rate / n
    shifted = burst.iq * np.exp(-2j * np.pi * offset * np.arange(burst.iq.size) / rate)
    filtered = signal.fftconvolve(shifted, signal.firwin(77, 39000, fs=rate), mode="same")
    step = rate / 40000
    delay = round(step / 2)
    # Keep the original phase grid first. For fractional samples per
    # symbol also integrate over the remaining part of a full symbol.
    products = (filtered[delay:] * filtered[:-delay].conj()).imag
    for width, phases in ((delay, 10), (int(np.ceil(step - delay)), 25)):
        if phases == 25 and width == delay:
            break
        track = ndimage.uniform_filter1d(products, width)
        votes: Counter[bytes] = Counter()
        for phase in range(phases):
            indices = np.arange(phase * step / phases, len(track) - 1, step).round().astype(int)
            bits = (track[indices] < 0).astype(np.uint8)
            for at in _find(bits, SYNC_ZWAVE, 1):
                if at < 88 or np.count_nonzero(np.diff(bits[at - 88 : at - 8])) < 69:
                    continue
                checked = _zwave_frame(bits[at:], "R2")
                if checked and checked[0].checked:
                    frame, word = checked
                    votes[word] += 1
                    if votes[word] >= 2:
                        return frame
                    break
    return None


@cache
def _whitening(count: int) -> Bits:
    """The sequence of x^9 + x^5 + 1 that starts with nine ones."""
    out = [1] * 9
    while len(out) < count:
        out.append(out[-9] ^ out[-4])
    return np.array(out[:count], np.uint8)


def _x3d(bits: Bits) -> Iterator[_Frame]:
    for at in _find(bits, SYNC_X3D, 1):
        rest = bits[at : at + 8 * X3D_LONGEST]
        data = _pack(rest ^ _whitening(rest.size))
        # the length counts itself and the checksum
        if len(data) < 4 or not 10 <= data[0] <= X3D_LONGEST:
            continue
        frame = data[: data[0]]
        good = len(frame) == data[0] and _crc(frame[:-2], 0x1021, 0) == frame[-2] << 8 | frame[-1]
        message = X3D_MESSAGES[frame[3]] if frame[3] < len(X3D_MESSAGES) else "other"
        yield _Frame("x3d", "X3D", good, message=message if good else None)


def _sun_psdu(bits: Bits) -> bytes | None:
    """Uncoded SUN-FSK with whitening and a two-byte FCS, up to 127 bytes."""
    if bits.size < 16 or not np.array_equal(bits[:9], SYNC_ZIGBEE[-9:]):
        return None
    size = int(np.packbits(bits[8:16])[0])
    body = bits[16 : 16 + 8 * size]
    if size < 5 or body.size != 8 * size:
        return None
    # SUN-FSK sends PN9 feedback first. In transmission order the
    # reflected KERMIT check has zero remainder including the FCS.
    plain = body ^ _whitening(body.size + 9)[9:]
    if _crc(_pack(plain), 0x1021, 0):
        return None
    return np.packbits(plain, bitorder="little").tobytes()


def _zigbee(values: Floats, bits: Bits) -> Iterator[_Frame]:
    """Check the SUN-FSK physical frame on the smart meter channel plan."""
    for at in _find(bits, SYNC_ZIGBEE, 1):
        start = at - SYNC_ZIGBEE.size
        carrier = float(values[start : start + 24].mean())  # as many ones as zeros
        for first, count in ZIGBEE_CHANNELS:
            channel = round((carrier - first) / 200_000)
            away = abs(carrier - first - 200_000 * channel)
            if 0 <= channel < count and away <= ZIGBEE_OFF_HZ:
                # The marker includes the first nine bits of the PHY header.
                if np.array_equal(bits[at - 25 : at - 9], SYNC_ZIGBEE[-25:-9]) and (
                    psdu := _sun_psdu(bits[at - 9 :])
                ):
                    yield _Frame(
                        "zigbee-subghz", "KERMIT", True, size=len(psdu), wire=psdu, onset=start
                    )
                else:
                    yield _Frame("zigbee-subghz", "", False, plain=True)
                break


def _sun_fsk(
    burst: _Burst, rate_hz: int, centre_hz: float, mode: _Mode
) -> Iterator[tuple[_Frame, float]]:
    """A whole frame needs the last symbol even where the envelope has started to fall."""
    if rate_hz < 200_000 or burst.seconds > 0.020:
        return
    x = np.convolve(burst.iq, signal.firwin(33, 96_000, fs=rate_hz), mode="same")
    track = np.angle(x[1:] * x[:-1].conj()) * (rate_hz / (2 * np.pi))
    nominal = rate_hz / mode.baud
    smooth = _box(track, 0.8 * nominal)
    trim = round(0.00015 * rate_hz)
    period = _packet_period(smooth[trim:-trim], nominal, mode.tolerance)
    # Start at the centre of the eye, where the tones are furthest apart.
    clock = np.exp(-2j * np.pi * np.arange(smooth.size) / period)
    peak = -np.angle(clock @ (smooth - smooth.mean()) ** 2) / (2 * np.pi)
    for phase in (peak % 1, (peak - 0.15) % 1, (peak + 0.15) % 1):
        indices = np.arange(phase * period, smooth.size, period).astype(int)
        values = smooth[indices] + centre_hz
        found = [frame for frame in _frames(values, mode) if frame.checked]
        if found:
            for frame in found:
                yield frame, rate_hz / period
            return


# The UART sends each Manchester-coded nibble least significant bit first.
RAMSES_SYNC = _bits("011001100101010101010110010101")
RAMSES_MESSAGES = ("request", "information", "write", "response")


def _ramses(bits: Bits) -> Iterator[_Frame]:
    for at in _find(bits, RAMSES_SYNC, 0):
        rest = bits[at:]
        rows = rest[: rest.size // 10 * 10].reshape(-1, 10)
        serial = np.packbits(rows[:, 1:9][:, ::-1], axis=1).ravel()
        ends = np.flatnonzero(serial == 0x35)
        if not ends.size:
            continue
        end = int(ends[0])
        if end < 16 or end % 2 or rows[: end + 1, 0].any() or not rows[: end + 1, 9].all():
            continue
        pairs = np.unpackbits(serial[:end]).reshape(-1, 2)
        if (pairs[:, 0] == pairs[:, 1]).any():
            continue
        data = _pack(pairs[:, 1])
        # evofw3 get_hdr_flags: header, three bytes per address, optional
        # one-byte parameters, then the two-byte opcode and payload length.
        addresses = (3, 1, 2, 2)[data[0] >> 2 & 3]
        length_at = 1 + 3 * addresses + (data[0] & 3).bit_count() + 2
        if length_at >= len(data) - 1 or data[length_at] != len(data) - length_at - 2:
            continue
        total = sum(data) % 256
        # The high-bit variant has no published specification. Keep it distinct.
        if total == 0 or (total == 1 and data[0] & 0x80):
            yield _Frame(
                "ramses2",
                "sum-one" if total else "sum-zero",
                True,
                wire=data,
                onset=at - len(RAMSES_SYNC),
                message=RAMSES_MESSAGES[data[0] >> 4 & 3],
                size=len(data),
            )


def _toyota(bits: Bits, baud: float) -> Iterator[_Frame]:
    for at in _find(bits, _bits("101010011110"), 0):
        # The 20 kchip/s layout shares the last chip of sync with the
        # first Manchester pair. Check all 72 bit boundaries in either case.
        if baud == 20_000:
            at -= 1
        if at + 144 > bits.size:
            continue
        first, second = bits[at : at + 144 : 2], bits[at + 1 : at + 144 : 2]
        if (bits[at - 1 : at + 143 : 2] == first).any():
            continue
        data = _pack((first == second).astype(np.uint8))
        pressure = ((data[4] << 1) & 255) | (data[5] >> 7)
        if pressure ^ data[7] != 255:
            continue
        check = 0x80
        for byte in data[:8]:
            check ^= byte
            for _ in range(8):
                check = ((check << 1) ^ (7 if check & 128 else 0)) & 255
        if check == data[8]:
            yield _Frame("toyota-tpms", "CRC-8", True, size=9)


def _has_transitions(body: bytes) -> bool:
    """Reject a stuck tone across the checked bits. Every CRC value is possible."""
    return any(body) and min(body) != 255


def _si443x(bits: Bits, baud: float) -> Iterator[_Frame]:
    for at in _find(bits, _bits("0010110111010100"), 0):
        # Include the alternating preamble in the test. A short sync and
        # a 16-bit check alone are too easy to find in a long recording.
        if at < 32 or (np.diff(bits[at - 32 : at - 16]) == 0).any():
            continue
        data = _pack(bits[at:])
        if len(data) < 7:
            continue
        ends = [5 + data[4]]
        if baud == 4800:
            ends.extend(n for n in (len(data) - 2, len(data) - 3) if n >= 8)
        for end in ends:
            if end + 2 > len(data):
                continue
            check = int.from_bytes(data[end : end + 2], "big")
            body = data[:end]
            if _has_transitions(body) and _crc(body, 0x8005, 0) == check:
                yield _Frame(
                    "si443x",
                    "length" if end == ends[0] else "fixed",
                    True,
                    size=end,
                    wire=data[: end + 2],
                    onset=at - 32,
                )
                break


def _telemetry(bits: Bits) -> Iterator[_Frame]:
    # A sustained low tone ends at the first Manchester pair.
    for at in _find(bits, _bits("0" * 40 + "10" * 16), 0):
        chips = bits[at : at + 144]
        if chips.size != 144 or (chips[::2] == chips[1::2]).any():
            continue
        data = _pack(chips[::2])
        if data[0] not in (0xAA, 0x55):
            continue
        check = 0
        for byte in data[1:8]:
            check ^= byte
            for _ in range(8):
                check = (check >> 1) ^ (0x8C if check & 1 else 0)
        if check == data[8]:
            yield _Frame(
                "telemetry-crc8",
                "MAXIM-DOW",
                True,
                size=11,
                wire=data[1:9],
                onset=at - 72,
                sequence=data[3] >> 3 & 7,
            )


def _cc_packet(bits: Bits) -> bytes | None:
    """TI variable length frame with PN9 whitening and CRC-16/CMS."""
    if bits.size < 32:
        return None
    length = int(np.packbits(bits[:8])[0]) ^ 255
    count = 8 * (length + 3)
    if not length or count > bits.size:
        return None
    # PN9 sends the low bit of the register first within each byte.
    mask = _whitening(count).reshape(-1, 8)[:, ::-1].ravel()
    data = _pack(bits[:count] ^ mask)
    return data if _crc(data, 0x8005, 0xFFFF) == 0 else None


def _training(bits: NDArray, sync: int) -> int:
    """Include the alternating training symbols ahead of a sync word."""
    while sync > 1 and bits[sync - 1] != bits[sync - 2]:
        sync -= 1
    return max(0, sync - 1)


def _e9ca(bits: Bits) -> Iterator[_Frame]:
    for at in _find(bits, _bits(f"{0xE9CAE9CA:032b}"), 0):
        if at < 44 or (np.diff(bits[at - 44 : at - 32]) == 0).any():
            continue
        if data := _cc_packet(bits[at:]):
            yield _Frame(
                "e9ca", "PN9", True, size=data[0], wire=data, onset=_training(bits, at - 32)
            )


def _cc_fast(values: Floats, power: Floats) -> Iterator[_Frame]:
    """Find a repeated sync word without assuming or keeping its value."""
    bits = values > 0
    different = np.cumsum(np.r_[0, bits[16:] != bits[:-16]])
    edges = np.cumsum(np.r_[0, bits[1:] != bits[:-1]])
    starts = np.flatnonzero(different[16:] == different[:-16])
    starts = starts[(starts >= 24) & (starts + 64 <= bits.size)]
    pending = []
    for start in starts[edges[starts - 1] - edges[starts - 24] >= 21]:
        # An alternating preamble and a steady tone also repeat every 16 bits.
        if edges[start + 15] - edges[start] in (0, 15):
            continue
        lead = values[start - 24 : start]
        offset = float(lead.mean())
        if abs(offset) > 14_000 or np.count_nonzero(np.diff(lead > offset)) < 21:
            continue
        if data := _cc_packet((values[start + 32 :] > offset).astype(np.uint8)):
            length = data[0]
            # A damaged length can select a shorter packet with a chance
            # checksum inside a longer transmission. Check for the falling edge.
            end = start + 32 + 8 * (length + 3)
            edge = end + 7 > power.size or (
                power[end + 1 : end + 7].mean() <= 0.70 * power[end - 24 : end].mean()
            )
            frame = _Frame(
                "cc-76800", "CMS", True, size=length, wire=data, onset=_training(bits, int(start))
            )
            pending.append((frame, end, edge))
    # A following checked preamble can replace the falling edge on a continuous carrier.
    accepted = []
    for frame, end, edge in reversed(pending):
        if edge or (accepted and abs(accepted[-1].onset - end) <= 8):
            accepted.append(frame)
    yield from reversed(accepted)


def _pattern(values: Floats) -> Iterator[_Frame]:
    """A 128-bit pattern has three redundant bits but no known checksum."""
    bits = (values > 0).astype(np.uint8)
    for stop in _find(bits, _bits(f"{0x2504:016b}"), 0):
        start = stop - 16
        frame = bits[start : start + 128]
        if start < 32 or frame.size < 128 or abs(values[start - 32 : start].mean()) > 15_000:
            continue
        if np.count_nonzero(bits[start - 32 : start] != np.arange(32) % 2) > 2:
            continue
        # Only the relationship between the three fields is retained.
        low = 2 * int(frame[26]) + int(frame[27])
        if frame[23] == (low == 3) and 2 * int(frame[30]) + int(frame[31]) == (low + 1) % 4:
            yield _Frame("fsk-2504", "2504", False, plain=True, size=16)


def _sum8(values: Floats) -> Iterator[_Frame]:
    bits = (values > 0).astype(np.uint8)
    for at in _find(bits, _bits(f"{0x2DD4:016b}"), 0):
        if at < 40 or at + 96 > bits.size:
            continue
        if np.count_nonzero(np.diff(bits[at - 40 : at - 16])) < 21:
            continue
        if np.abs(values[at - 40 : at]).mean() < 0.55:
            continue
        body = _pack(bits[at : at + 96])
        if sum(body[:-1]) % 256 == body[-1]:
            yield _Frame("paired-2400", "sum8", True, size=12, wire=body, onset=at - 40)


def _mode_n_b(bits: Bits) -> Iterator[_Frame]:
    for at in _find(bits, _bits(f"{0xF672:016b}"), 0):
        if at < 28 or at + 96 > bits.size or (np.diff(bits[at - 28 : at - 16]) == 0).any():
            continue
        size = 1 + int(np.packbits(bits[at : at + 8])[0])
        if at + size * 8 <= bits.size and _format_b_good(_pack(bits[at : at + size * 8])):
            blocks = 1 if size <= 128 else 2
            yield _Frame(
                "mbus-n-b",
                "B",
                True,
                wire=_pack(bits[at : at + size * 8]),
                onset=at - 28,
                size=size,
                blocks=blocks,
                good_blocks=blocks,
            )


def _reflected(data: bytes, polynomial: int) -> int:
    value = 0
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (polynomial if value & 1 else 0)
    return value


def _hopper_packet(bits: Bits) -> bool:
    packet = _pack(bits)
    # The four header bytes are outside the check. The last holds the size.
    return (
        len(packet) == 64
        and packet[3] == 64
        and _has_transitions(packet[4:-2])
        and _reflected(packet[4:-2], 0xA001) == int.from_bytes(packet[-2:], "little")
    )


def _hopper(burst: _Burst, rate_hz: int, mode: _Mode) -> tuple[_Frame, float] | None:
    """Lock to the preamble and hold the clock across the long low tone."""
    nominal = rate_hz / mode.baud
    symbols_in_burst = burst.iq.size / nominal
    if not 591 / (1 + mode.tolerance) <= symbols_in_burst <= 1184 / (1 - mode.tolerance):
        return None
    # The alternating preamble gives the midpoint even when the low tone
    # dominates the rest of the packet. Skip the leading power ramp.
    middle = float(burst.track[round(8 * nominal) : round(56 * nominal)].mean())
    phase = -2j * np.pi * np.arange(burst.iq.size) / rate_hz
    upper = burst.iq * np.exp((middle + 11_500) * phase)
    lower = burst.iq * np.exp((middle - 11_500) * phase)

    def tones(size: int) -> tuple[Floats, Floats]:
        high = np.abs(ndimage.uniform_filter1d(upper, size)) ** 2
        return high, high - np.abs(ndimage.uniform_filter1d(lower, size)) ** 2

    # With so few transitions the power ramp can skew a phase discriminator.
    # The energy in the two tones gives a cleaner clock through the long low tone.
    initial = tones(round(nominal))
    fitted = _packet_period(initial[1], nominal, mode.tolerance)
    prefix = _bits("10" * 32 + f"{0x2DD4:016b}")
    # A long uninterrupted tone leaves no edges to keep the fitted clock
    # on track. Try the nominal grid as well, stopping at the first CRC.
    for period in (fitted, nominal):
        grid = np.rint(np.arange(592) * period).astype(int)
        starts = burst.iq.size - grid[-1]
        if starts <= 0:
            continue
        offsets = grid[:80].tolist()
        for width in (1.0, 1.25, 1.5):
            high, delta = initial if width == 1.0 else tones(round(width * period))
            # Walk the sampling phase one sample at a time. Every candidate
            # must have a complete body, an exact sync and an alternating lead.
            # Accumulate one symbol at a time so memory grows only with the burst.
            scores = np.zeros(starts)
            for at, bit in zip(offsets, prefix, strict=True):
                if bit:
                    scores += delta[at : at + starts]
                else:
                    scores -= delta[at : at + starts]
            start = int(np.argmax(scores))
            symbols = delta[start + grid]
            wrong = (symbols[:80] > 0) != prefix
            if wrong[64:].any() or wrong[:64].sum() > 8:
                continue
            body = symbols[80:]
            bits = (body > 0).astype(np.uint8)
            if _hopper_packet(bits):
                return _Frame(
                    "fhss-23000", "ARC", True, size=64, wire=_pack(bits)[4:]
                ), rate_hz / period
            # Average only the sparse section. Preserve isolated, strong high
            # symbols and leave the header, early data and CRC untouched.
            quiet = slice(56, 496)
            if width == 1.0 and bits[quiet].mean() <= 0.12:
                floor = np.median(high[start + grid[80:][quiet]])
                bits[quiet] = (ndimage.uniform_filter1d(body[quiet], 9) > 0) | (
                    body[quiet] > 12 * floor
                )
                if _hopper_packet(bits):
                    return _Frame(
                        "fhss-23000", "ARC", True, size=64, wire=_pack(bits)[4:]
                    ), rate_hz / period
    return None


def _mbus_2400(bits: Bits) -> Iterator[_Frame]:
    for at in _find(bits, _bits(f"{0xF68D:016b}"), 1):
        if at < 32 or (np.diff(bits[at - 32 : at - 16]) == 0).any():
            continue
        long_lead = at >= 40 and (np.diff(bits[at - 40 : at - 16]) != 0).all()
        data = _pack(bits[at : at + 8 * 300])
        if len(data) < 12 or data[0] < 9 or not _mbus_good(data[:12]):
            continue
        good = total = 1
        for n, start in enumerate(range(9, data[0], 16)):
            size = min(16, data[0] - start) + 2
            block = data[12 + 18 * n : 12 + 18 * n + size]
            total += 1
            if len(block) == size and _mbus_good(block):
                good += 1
        # With only 16 alternating symbols require two independently
        # checked blocks. This adds 16 CRC bits for eight fewer lead bits.
        if not long_lead and good < 2:
            continue
        yield _Frame(
            "mbus-2400",
            "A",
            True,
            wire=data,
            onset=at - 16,
            size=data[0],
            blocks=total,
            good_blocks=good,
        )


def _v23_track(track: Floats, rate_hz: float) -> Floats:
    """Move the 1300 and 2100 Hz tones to either side of zero and measure the rotation."""
    phase = -2j * np.pi * 1700 * np.arange(track.size) / rate_hz
    shifted = (track - np.median(track)) * np.exp(phase)
    taps = signal.firwin(round(rate_hz / 500) | 1, 900, fs=rate_hz)
    audio = signal.fftconvolve(shifted, taps, mode="same")
    return np.angle(audio[:-1] * audio[1:].conj())


def _v23(bits: Bits) -> Iterator[_Frame]:
    # At least 20 idle marks, seven consecutive 8N1 characters and 16 CRC
    # bits give 50 constrained bits even for the shortest accepted frame.
    for at in _find(bits, _bits("1" * 20 + "0"), 0):
        rest = bits[at - 1 :]
        rows = rest[: rest.size // 10 * 10].reshape(-1, 10)
        bad = np.flatnonzero((rows[:, 0] != 0) | (rows[:, 9] != 1))
        rows = rows[: int(bad[0])] if bad.size else rows
        if len(rows) < 7:
            continue
        data = _pack(rows[:, 1:9][:, ::-1].ravel())
        check = int.from_bytes(data[-2:], "little")
        body = data[1:-2]
        if _has_transitions(body) and _reflected(body, 0x8408) == check:
            yield _Frame("v23-kermit", "KERMIT", True, size=len(data), wire=data[1:], onset=at - 1)


def _paired(bits: Bits) -> Iterator[_Frame]:
    """40 alternating symbols and a variable 24-bit prefix precede the size.

    At least 34 changes in 39 steps, a fixed size and a 16-bit CRC pass
    together with probability below 8e-14 per random starting position.
    """
    for after in _find(bits, _bits("00101010"), 0):
        start = after - 72
        if start < 0 or after + 336 > bits.size:
            continue
        if np.count_nonzero(np.diff(bits[start : start + 40])) < 34:
            continue
        packet = _pack(bits[after - 8 : after + 336])
        if _crc(packet[:-2], 0x1021, 0xFFFF) == int.from_bytes(packet[-2:], "little"):
            yield _Frame("paired-fsk", "IBM-3740", True, size=len(packet), wire=packet, onset=start)


def _frames(values: Floats, mode: _Mode) -> Iterator[_Frame]:
    """Frames in symbols given as frequencies in Hz."""
    if mode.name == "Pattern":
        yield from _pattern(values)
        return
    if mode.name == "Sum8":
        yield from _sum8(values)
        return
    upper = (values > (0 if mode.name == "Paired" else _middle(values))).astype(np.uint8)
    for bits in (upper, 1 - upper):
        if mode.name == "E9CA":
            yield from _e9ca(bits)
        elif mode.name == "NB":
            yield from _mode_n_b(bits)
        elif mode.name == "N":
            yield from _mbus_2400(bits)
        elif mode.name == "V.23":
            yield from _v23(bits)
        elif mode.name == "RAMSES":
            yield from _ramses(bits)
        elif mode.name == "Toyota":
            yield from _toyota(bits, mode.baud)
        elif mode.name == "Paired":
            yield from _paired(bits)
        elif mode.name == "Si443x":
            yield from _si443x(bits, mode.baud)
        elif mode.name == "Telemetry":
            yield from _telemetry(bits)
        elif mode.name == "T/C":
            yield from _mbus_tc(bits)
        elif mode.name == "S":
            yield from _mbus_s(bits)
        elif mode.name == "X3D":
            yield from _x3d(bits)
        elif mode.name == "Zigbee":
            yield from _zigbee(values, bits)
        elif mode.name == "R1":
            for half in (bits[: bits.size // 2 * 2], bits[1 : (bits.size + 1) // 2 * 2 - 1]):
                for frame in _zwave(half[: half.size // 2 * 2 : 2], "R1"):
                    yield replace(frame, onset=frame.onset * 2)
        else:
            yield from _zwave(bits, mode.name)


def _fixed(burst: _Burst, rate_hz: int, mode: _Mode) -> Iterator[tuple[_Frame, float]]:
    """Hold the symbol clock through unmodulated stretches and the last few chips."""
    if mode.name == "Hopper":
        if hop := _hopper(burst, rate_hz, mode):
            yield hop
        return
    nominal = rate_hz / mode.baud
    if mode.type == "wmbus":
        # Even a link-only read needs sync and twelve octets. Mode S
        # Manchester-codes each bit. Allow the fastest clock and any phase.
        minimum = len(SYNC_S) + 16 * 12 if mode.name == "S" else len(SYNC_TC) + 16 + 8 * 12
        if burst.track.size < (minimum - 1) * nominal / (1 + mode.tolerance):
            return
    power = None
    fit = None
    if mode.name == "Sum8":
        if rate_hz < 160_000 or burst.iq.size < 135 * nominal / (1 + mode.tolerance):
            return
        # Reject signals between the widely spaced tones before integration.
        mixer = np.exp(-2j * np.pi * 63_500 * np.arange(burst.iq.size) / rate_hz).astype(
            np.complex64
        )
        width = round(rate_hz / 24_000)
        high, low = (
            ndimage.uniform_filter1d(
                abs(ndimage.uniform_filter1d(burst.iq * tone, width)) ** 2, round(0.75 * nominal)
            )
            for tone in (mixer, mixer.conj())
        )
        track = (high - low) / (high + low + 1e-30)
    elif mode.name == "NB":
        # Keep both edges when the measured envelope is shorter than the frame.
        # Remove neighbouring carriers before the discriminator, then use
        # the same samples per symbol whichever rate the channel bank chose.
        cut = signal.resample_poly(burst.iq, 24_000, rate_hz)
        rate_hz = 24_000
        nominal = rate_hz / mode.baud
        disc = np.angle(cut[1:] * cut[:-1].conj())
        track = ndimage.gaussian_filter1d(disc, nominal / 4)
    elif mode.name in {"CC", "Pattern"}:
        if mode.name == "Pattern" and burst.seconds > 0.005:
            return
        if rate_hz < 220_000 or burst.seconds > 0.05:
            return
        clean = np.convolve(burst.iq, signal.firwin(33, 102_000, fs=rate_hz), mode="same")
        disc = np.angle(clean[1:] * clean[:-1].conj()) * (rate_hz / (2 * np.pi))
        if mode.name == "CC":
            power = np.abs(clean) ** 2
        track = _box(disc, 0.66 * nominal)
        if mode.name == "Pattern":
            # Fit the 160-symbol frame itself. A millisecond of padding
            # contains almost as many noise samples as the packet has data.
            width = min(round(160 * nominal), track.size)
            energy = np.r_[0, np.cumsum(np.abs(clean[:-1]) ** 2)]
            first = int(np.argmax(energy[width:] - energy[:-width]))
            fit = track[first : first + width]
    elif mode.name == "Paired":
        if rate_hz < 125_000 or burst.iq.size < 407 * nominal / (1 + mode.tolerance):
            return
        # Energy in each tone over one symbol. The clipped discriminator
        # alone loses the acquisition bits when the burst starts in noise.
        turn = np.exp(-2j * np.pi * 36_000 * np.arange(burst.iq.size) / rate_hz).astype(
            np.complex64
        )
        high = np.abs(ndimage.uniform_filter1d(burst.iq * turn, round(nominal))) ** 2
        low = np.abs(ndimage.uniform_filter1d(burst.iq * turn.conj(), round(nominal))) ** 2
        track = (high - low) / (high + low + 0.4 * np.median(high + low) + 1e-30)
    elif mode.name == "V.23":
        track = _box(_v23_track(burst.track, rate_hz), 0.5 * nominal)
    else:
        track = _box(burst.track, 0.7 * nominal)
    trim = round(0.001 * rate_hz) if mode.name in {"Paired", "Sum8"} else 0
    if mode.name == "NB":
        trim = round(0.003 * rate_hz)
    if fit is None:
        fit = track[trim : track.size - trim]
    period = _packet_period(fit, nominal, mode.tolerance)
    if mode.type == "wmbus":
        # One bad clock estimate can move the last chip across an edge.
        # A sync or a valid link header alone must not stop the other phases.
        for step in dict.fromkeys((period, nominal)):
            for phase in (0.5, 0.25, 0.75, 0.0):
                at = np.arange(phase * step, track.size, step).astype(int)
                for frame in _frames(track[at[at < track.size]], mode):
                    if frame.checked:
                        yield frame, rate_hz / step
        return
    grids = []
    phases = (0.5, 0.25, 0.75, 0.0)
    if mode.name == "E9CA":
        phases += (0.125, 0.375, 0.625, 0.875)
    for phase in phases:
        # A fractional step can round the last point up to the exclusive end.
        at = np.arange(phase * period, track.size, period).astype(int)
        at = at[at < track.size]
        if power is not None:
            if hits := list(_cc_fast(track[at], power[at])):
                for frame in hits:
                    yield frame, rate_hz / period
                return
        else:
            grids.append(track[at])
    if mode.name == "E9CA":
        # The strongest separation can be a neighbouring tone. Keep the
        # first phase with an exact training sequence, sync and frame CRC.
        for grid in sorted(grids, key=lambda v: float(v.std()), reverse=True):
            if hits := list(_frames(grid, mode)):
                for frame in hits:
                    yield frame, rate_hz / period
                return
    elif mode.name == "NB":
        # Lock to the greatest tone separation before reading the CRC.
        # A late sample can miss the last bit.
        for frame in _frames(max(grids, key=lambda v: float(v.std())), mode):
            yield frame, rate_hz / period
    elif mode.name == "N":
        groups = [list(_frames(values, mode)) for values in grids]
        for frame in max(groups, key=lambda group: sum(f.good_blocks or 0 for f in group)):
            yield frame, rate_hz / period
    else:
        for values in grids:
            if found := list(_frames(values, mode)):
                for frame in found:
                    yield frame, rate_hz / period
                break


# Devices known only by their pulses


def _groups(lengths: Floats) -> tuple[NDArray[np.int64], int, float]:
    """Sort lengths into at most three clear sizes: the size of each (-1 for none), how many, and the share sorted."""
    logs = np.sort(np.log(lengths))
    left = np.ones(logs.size, bool)
    middles: list[float] = []
    for _ in range(3):
        # the stretch of a third of an octave or so that holds the most lengths
        counts = np.searchsorted(logs, logs + 0.25, "right") - np.arange(logs.size)
        counts[~left] = 0
        best = int(np.argmax(counts))
        if counts[best] < max(3, 0.05 * logs.size):
            break
        middle = float(np.median(logs[best : best + counts[best]]))
        middles.append(middle)
        left &= np.abs(logs - middle) > 0.35
    if not middles:
        return np.full(lengths.size, -1), 0, 0.0
    away = np.abs(np.log(lengths)[:, None] - np.array(sorted(middles)))
    group = np.where(away.min(axis=1) < 0.2, np.argmin(away, axis=1), -1)
    return group, len(middles), float(np.mean(group >= 0))


def _pulses(subject: Channel, smooth_s: float) -> tuple[Floats, Floats] | None:
    """Lengths in seconds of the pulses and of the gaps after them, when the carrier is keyed on and off."""
    rate = subject.rate_hz
    iq = subject.iq[: round(10 * rate)]
    size = max(1, round(smooth_s * rate))
    if size > iq.size:
        # Convolution's "same" mode keeps the longer input's length.
        smooth = np.convolve(iq, np.full(size, 1 / size, np.float32), "same")
    elif size == 1:
        smooth = iq
    else:
        # The default origin centres even and odd windows as convolution does.
        smooth = ndimage.uniform_filter1d(iq, size, mode="constant")
    power = np.abs(smooth) ** 2
    # the quietest quarter of noise lies below 0.288 of its mean
    noise = min(subject.noise_power, float(np.percentile(power, 25)) / 0.288)
    strong = power[power > max(4 * noise, 0.25 * float(power.max()))]
    if strong.size < 0.002 * rate:
        return None
    level, floor = np.sqrt(float(np.median(strong))), np.sqrt(noise)
    if level < 2.5 * floor:
        return None
    envelope = np.sqrt(power)
    on = envelope > floor + 0.45 * (level - floor)
    edges = np.flatnonzero(np.diff(np.concatenate([[0], on.view(np.int8), [0]]))).reshape(-1, 2)
    # noise makes a few weak or very short pulses, and very short gaps
    least = 0.3 * float(np.median(edges[:, 1] - edges[:, 0]))
    tops = np.maximum.reduceat(envelope, edges[:, 0])
    edges = edges[(edges[:, 1] - edges[:, 0] > least) & (tops > floor + 0.65 * (level - floor))]
    if edges.shape[0] < 24:
        return None
    apart = np.flatnonzero(edges[1:, 0] - edges[:-1, 1] > least)
    edges = np.stack(
        [edges[np.append(0, apart + 1), 0], edges[np.append(apart, edges.shape[0] - 1), 1]], axis=1
    )
    if edges.shape[0] < 24:
        return None
    pulses = (edges[:, 1] - edges[:, 0]) / rate
    gaps = np.append(edges[1:, 0] - edges[:-1, 1], round(rate)) / rate
    return pulses, gaps


def _ook(subject: Channel) -> Evidence | None:
    best = None
    for smooth_s in (60e-6, 150e-6, 300e-6):  # a weak signal needs more, short pulses bear less
        found = _keying(subject, smooth_s)
        if found and found.certainty == Certainty.MEASURED:
            return found
        best = best or found
    return best


def _keying(subject: Channel, smooth_s: float) -> Evidence | None:
    found = _pulses(subject, smooth_s)
    if found is None:
        return None
    pulses, gaps = found
    typical = float(np.median(gaps))
    inside = gaps < 6 * typical
    if not 40e-6 < np.median(pulses) < 5e-3 or typical > 10e-3 or inside.mean() < 0.7:
        return None
    pulse_group, pulse_kinds, pulse_share = _groups(pulses)
    gap_group, gap_kinds, gap_share = _groups(gaps[inside])
    sorted_share = min(pulse_share, gap_share)
    # pulses that are all alike with gaps that are all alike carry nothing: that is a clock, not a device
    if sorted_share < 0.8 or pulse_kinds + gap_kinds < 3:
        return None
    word = np.full(gaps.size, -1)
    word[inside] = gap_group
    marks = list(zip(pulse_group.tolist(), word.tolist(), strict=True))
    packets: list[tuple[tuple[int, int], ...]] = []
    start = 0
    for stop in np.flatnonzero(~inside).tolist():
        packets.append(tuple(marks[start : stop + 1]))
        start = stop + 1
    same = sum(
        len(a) == len(b) >= 12
        and len(set(a[:-1])) > 1
        and sum(x == y for x, y in zip(a, b, strict=True)) >= 0.9 * len(a)
        for a, b in itertools.pairwise(packets)
    )
    facts: dict[str, FactValue] = {
        "pulse": round(float(np.percentile(pulses, 20)) * 1e6),
        "carries": "data",
    }
    if same:
        return Evidence("ook-device", Certainty.MEASURED, score_count(same + 1, 2), facts)
    if sorted_share < 0.95:
        return None
    return Evidence("ook-device", Certainty.LIKELY, 0.0, facts)


@dataclass(frozen=True, slots=True)
class _Keyed:
    baud: float
    levels: int
    deviation_hz: float
    line_db: float
    bits: Bits


def _keyed(track: Floats, rate_hz: float, least: int) -> _Keyed | None:
    """Symbol rate and number of levels of a frequency-shift signal about which nothing is known."""
    best = _Rate(0, 0)
    for length in (1, 2, 4, 8, 16):
        rate = _rate(_box(track, length), rate_hz, 600, rate_hz / max(2.2, 1.2 * length))
        if rate.line_db > best.line_db:
            best = rate
    if best.line_db < 15 or track.size * best.baud / rate_hz < least:
        return None
    values = _symbols(track, rate_hz, best.baud)
    if values.size < least:
        return None
    middle = _middle(values)
    away = np.abs(values - middle)
    bits = (values > middle).astype(np.uint8)
    if not 0.25 < bits.mean() < 0.75:
        return None
    if away.std() < TWO_LEVEL * away.mean():
        return _Keyed(best.baud, 2, float(away.mean()), best.line_db, bits)
    outer = away > away.mean()
    near, far = float(away[~outer].mean()), float(away[outer].mean())
    spread = float(np.sqrt(np.mean((away - np.where(outer, far, near)) ** 2)))
    if 0.2 < outer.mean() < 0.8 and 2.2 * near < far < 4.2 * near and spread < 0.2 * (far - near):
        return _Keyed(best.baud, 4, far, best.line_db, bits)
    return None


def _only_lines(subject: Channel) -> bool:
    """Whether nearly all the power sits in a few bare lines: carriers side by side, whose beat looks like symbols."""
    iq = subject.iq[: round(BURST_S * subject.rate_hz)]
    if subject.candidate.duty < 0.9 or iq.size < 0.2 * subject.rate_hz:
        return False
    power = np.abs(fft.fft(iq * np.hanning(iq.size))) ** 2
    noise = float(np.median(power))
    total = max(float(power.sum()) - noise * power.size, 1e-30)
    held = 0.0
    for _ in range(4):
        top = int(np.argmax(power))
        near = np.arange(top - 3, top + 4) % power.size
        held += float(power[near].sum())
        power[near] = 0
    return held > 0.9 * total


def _again(first: Bits, second: Bits) -> bool:
    """Whether two packets carry the same bits, whatever is lost at the ends."""
    short = min(first.size, second.size)
    if short < 48 or np.mean(np.diff(first.astype(int)) != 0) > 0.9:
        return False
    match = signal.correlate(first * 2.0 - 1.0, second * 2.0 - 1.0, "full")
    lags = signal.correlation_lags(first.size, second.size, "full")
    shared = np.minimum(first.size, second.size + lags) - np.maximum(0, lags)
    return bool(np.any((shared >= 0.8 * short) & (match >= 0.9 * shared)))


def _phase_keyed(subject: Channel) -> tuple[float, float] | None:
    """Symbol rate and strength of the rate's line of a phase-keyed signal, from half a second."""
    rate = subject.rate_hz
    iq = subject.active_iq[: round(BURST_S * rate)]
    if iq.size < 4096 or subject.envelope.std() < 0.1 * subject.envelope.mean():
        return None
    window = np.hanning(iq.size)
    power = np.abs(iq) ** 2
    lines = np.abs(fft.rfft((power - power.mean()) * window)) ** 2
    hz = rate / iq.size
    a, b = int(1000 / hz), int(0.45 * rate / hz)
    top = a + int(np.argmax(lines[a:b]))
    height = 10 * float(np.log10(lines[top] / np.median(lines[max(a, top - 500) : top + 500])))
    if height < 18:
        return None
    # phase keying with two or four steps leaves a bare line in the second or the fourth power; noise and voice do not
    for order in (2, 4):
        bent = np.abs(fft.fft((iq / np.sqrt(power.mean())) ** order * window)) ** 2
        if 10 * float(np.log10(bent.max() / np.median(bent))) > 30:
            plain = np.abs(fft.fft(iq * window)) ** 2
            if plain.max() < 0.1 * plain.sum():  # a carrier would leave one as well
                return top * hz, height
    return None


FACTS: Mapping[str, Fact] = {
    "rate": Fact("Bd", 50, 300_000),
    "deviation": Fact("Hz", 100, 200_000),
    "sequence_continues": Fact(flag=True),
    "bytes": Fact("", 1, 512),
    "mode": Fact(
        words=frozenset(
            {
                "S",
                "T",
                "C",
                "R1",
                "R2",
                "R3",
                "length",
                "fixed",
                "CRC-8",
                "MAXIM-DOW",
                "sum-zero",
                "sum-one",
                "PN9",
                "ARC",
                "IBM-3740",
                "B",
                "CMS",
                "2504",
                "sum8",
                "A",
                "KERMIT",
            }
        )
    ),
    "modulation": Fact(words=frozenset({"2-FSK", "4-FSK", "PSK"})),
    "message": Fact(words=frozenset({*X3D_MESSAGES, *RAMSES_MESSAGES, "other"})),
    "frames": Fact("", 1, 100_000),
    "blocks": Fact("", 1, 17),
    "good_blocks": Fact("", 1, 17),
    "pulse": Fact("µs", 20, 10_000),
}


class ShortRange:
    """Known frames first. Only when there are none does it fall back on describing the pulses."""

    name = "srd"
    version = 11
    scope: Literal["channel"] = "channel"
    types = (*PACKETS, "wmbus", "zwave", "x3d", "zigbee-subghz", "ook-device", "fsk-device", "data")
    needs: tuple[str, ...] = ()
    facts = FACTS

    def wants(self, candidate: Candidate) -> bool:
        return 1_500 <= candidate.width_hz <= 450_000 and candidate.snr_db > 3

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        if subject.seconds < 0.002:
            return []
        bursts = _bursts(subject)
        if named := self.named(subject, bursts):
            return [named]
        if _only_lines(subject):
            return []
        found = _ook(subject)
        # A smoothing filter can turn shifts in frequency into apparent pulses.
        # Repeated bits at a measured clock outweigh a guess from pulse lengths.
        if not found or found.certainty < Certainty.MEASURED:
            plain = self.plain(subject, bursts)
            if not found or (plain and plain.certainty > found.certainty):
                found = plain
        return [found] if found else []

    @staticmethod
    def named(subject: Channel, bursts: Sequence[_Burst]) -> Evidence | None:
        frames: list[tuple[_Mode, _Frame, float]] = []
        counters: list[tuple[float, int]] = []
        slow: list[_Burst] | None = None
        paired = None
        format_b = None
        # Only finish early when every separate burst has the R2 preamble and
        # passes the frame check at two timings. A mixed cut needs the full search.
        if len(bursts) >= 2 and R2.widths_hz[0] <= subject.candidate.width_hz <= R2.widths_hz[1]:
            for burst in bursts:
                checked_r2 = _r2_retry(burst, subject.rate_hz)
                if checked_r2 is None:
                    frames.clear()
                    break
                frames.append((R2, checked_r2, R2.baud))
        for mode in () if frames else MODES:
            if not mode.widths_hz[0] <= subject.candidate.width_hz <= mode.widths_hz[1]:
                continue
            narrow = mode.name in {"N", "NB", "V.23"}
            if narrow and slow is None:
                slow = _bursts(subject, slow=True)
            selected = slow if narrow and slow is not None else bursts
            if mode.name in {"Paired", "Sum8", "Pattern"}:
                if paired is None:
                    paired = _bursts(subject, background=True, pad_s=0.001)
                selected = paired
            if mode.name == "NB":
                if format_b is None:
                    format_b = _bursts(subject, slow=True, background=True, pad_s=0.003)
                selected = format_b
            for burst in selected:
                rate_hz = subject.rate_hz
                if burst.track.size < (76 if mode.name == "E9CA" else 80) * rate_hz / mode.baud:
                    continue
                if mode.type in PACKETS:
                    if burst.seconds > (SLOW_S if narrow else BURST_S):
                        continue
                    for frame, baud in _fixed(burst, rate_hz, mode):
                        frames.append((mode, frame, baud))
                        if frame.sequence is not None:
                            counters.append((burst.start_s, frame.sequence))
                    continue
                track = _box(burst.track, 0.6 * rate_hz / mode.baud)
                low, high = (mode.baud * (1 + side * mode.tolerance) for side in (-1, 1))
                rate = _rate(track, rate_hz, low, high)
                if rate.line_db < 8 and mode.name != "R2":
                    continue
                found = []
                if rate.line_db >= 8:
                    values = _symbols(burst.track, rate_hz, rate.baud)
                    if mode.name == "R2" and abs(_middle(values)) > subject.candidate.width_hz / 2:
                        continue
                    found = list(_frames(values + subject.candidate.centre_hz, mode))
                if mode.name == "R2" and not any(f.checked for f in found):
                    recovered = _r2_retry(burst, rate_hz)
                    if recovered:
                        frames.append((mode, recovered, mode.baud))
                        continue
                if mode.name == "Zigbee" and not any(f.checked for f in found):
                    checked = next(
                        _sun_fsk(burst, rate_hz, subject.candidate.centre_hz, mode), None
                    )
                    if checked:
                        frames.append((mode, *checked))
                        continue
                frames += [(mode, frame, rate.baud) for frame in found]
        good = [item for item in frames if item[1].checked]
        # A sync word with a sensible length, twice, is the waveform of the standard even if the checksum fails.
        plain = [item for item in frames if item[1].plain]
        kept = good or plain or (frames if len(frames) > 1 else [])
        if not kept:
            return None
        first = kept[0][1]
        kept = [item for item in kept if item[1].type == first.type]
        short_check = first.type == "zwave" and first.mode != "R3"
        # 40 bits of sync, a length in range and an 8-bit checksum: noise does that less than once in 10^8 recordings.
        # Another device with the same preamble is likelier, so the short checksum has to come right twice.
        decoded = bool(good) and (len(kept) > 1 or not short_check)
        facts: dict[str, FactValue] = {
            "rate": round(float(np.median([item[2] for item in kept]))),
            "frames": len(kept),
            "carries": "data",
        }
        if first.sequence is not None and len(counters) > 1:
            # Only the agreement with elapsed time leaves the detector.
            facts["sequence_continues"] = all(
                (second - first_count) % 8 == round((end - start) / 3.538) % 8
                for (start, first_count), (end, second) in itertools.pairwise(sorted(counters))
            )
        if first.blocks is not None and first.good_blocks is not None:
            facts["blocks"] = first.blocks
            facts["good_blocks"] = first.good_blocks
        if first.size is not None:
            facts["bytes"] = first.size
        if first.type in ("wmbus", "zwave", *PACKETS) or (
            first.type == "zigbee-subghz" and decoded
        ):
            facts["mode"] = first.mode
        if messages := Counter(item[1].message for item in kept if item[1].message):
            facts["message"] = messages.most_common(1)[0][0]
        secret = [item[1].encrypted for item in kept if item[1].encrypted is not None]
        if secret:
            facts["encrypted"] = any(secret)
        level = Certainty.DECODED if decoded else Certainty.MEASURED
        c = subject.candidate  # one of the two tones may have become a candidate of its own
        # Leave the next channel free on the narrower rasters.
        aside = {
            "x3d": 100_000,
            "fhss-23000": 10_000,
            "mbus-2400": 2000,
            "mbus-n-b": 2000,
            "v23-kermit": 2000,
        }.get(first.type, 60_000)
        covers = (c.low_hz - aside, c.high_hz + aside)
        return Evidence(first.type, level, score_count(len(kept), 1), facts, covers=covers)

    def plain(self, subject: Channel, bursts: Sequence[_Burst]) -> Evidence | None:

        if not bursts:
            shifted = _phase_keyed(subject) if subject.candidate.longest_s >= BURST_S else None
            return self._phase(*shifted) if shifted else None
        steady = bursts[0].seconds >= BURST_S
        # the turns of phase keying also look like levels of frequency, so it is tried first
        if steady and (shifted := _phase_keyed(subject)):
            return self._phase(*shifted)
        keyed = []
        for burst in bursts[:1] if steady else bursts:
            if found := _keyed(burst.track, subject.rate_hz, 300 if steady else 40):
                keyed.append(found)
            elif not keyed:
                break  # the longest burst shows no symbols, so the shorter ones will not either
        if not keyed:
            return None
        best = keyed[0]
        facts: dict[str, FactValue] = {
            "rate": round(best.baud),
            "deviation": round(best.deviation_hz),
            "modulation": f"{best.levels}-FSK",
            "carries": "data",
        }
        if steady:
            return Evidence("data", Certainty.MEASURED, self._low(best.line_db - 15), facts)
        if best.levels != 2:
            return None
        same = sum(_again(a.bits, b.bits) for a, b in itertools.combinations(keyed[:6], 2))
        level = Certainty.MEASURED if same else Certainty.LIKELY
        return Evidence("fsk-device", level, score_count(same, 1) if same else 0.0, facts)

    def _phase(self, baud: float, line_db: float) -> Evidence:
        facts: dict[str, FactValue] = {"rate": round(baud), "modulation": "PSK", "carries": "data"}
        return Evidence("data", Certainty.MEASURED, self._low(line_db - 18), facts)

    @staticmethod
    def _low(margin_db: float) -> float:
        """Any detector that knows the system must win, so the score of "data" stays near 0."""
        return 0.1 * score_db(margin_db)


class SplitShortRange:
    """Find short-range packets again when the candidate search cut them in two.

    The two tones of these signals stand so far apart that a strong one shows two humps with a deep dip between them.
    """

    name = "srd-split"
    version = 10
    scope: Literal["slice"] = "slice"
    types = (*PACKETS, "wmbus", "zwave", "x3d", "zigbee-subghz", "fsk-device")
    needs: tuple[str, ...] = ()
    facts = FACTS

    def wants(self, candidate: Candidate) -> bool:
        return (
            3_000 <= candidate.width_hz <= 150_000
            and candidate.longest_s < BURST_S
            and candidate.duty < 0.5
            and candidate.snr_db > 6
        )

    def examine(self, subject: SliceSubject, context: Context) -> Iterable[Evidence]:
        joined = sorted(self._joined(subject.candidates), key=lambda pair: -pair[0].snr_db)
        done: list[Candidate] = []
        for whole, adjacent in joined[:12]:
            if any(whole.low_hz < c.high_hz and c.low_hz < whole.high_hz for c in done):
                continue
            rate = min(500_000, context.rate_hz)
            width = min(1.4 * whole.width_hz, 0.9 * rate)
            parts, times = [], []
            for span in sorted(whole.spans, key=lambda s: -s.seconds)[:4]:
                start = max(0.0, span.start - 0.005)
                iq = subject.tune(
                    whole.centre_hz, width, start, min(span.seconds, BURST_S) + 0.01, rate
                )
                parts.append(iq)
                times.append(Span(start, start + iq.size / rate))
            noise = subject.survey.noise_density(whole.low_hz, whole.high_hz) * width
            channel = Channel(whole, rate, np.concatenate(parts), tuple(times), noise)
            bursts = _bursts(channel)
            named = ShortRange.named(channel, bursts)
            if not named and adjacent:
                # Only repeated two-tone packets justify joining unknown signals.
                plain = ShortRange().plain(channel, bursts)
                if plain and plain.type == "fsk-device" and plain.certainty == Certainty.MEASURED:
                    named = replace(plain, covers=(whole.low_hz, whole.high_hz))
            if named:
                done.append(whole)
                yield replace(named, candidate=whole)

    @staticmethod
    def _joined(candidates: Sequence[Candidate]) -> Iterator[tuple[Candidate, bool]]:
        """Neighbours that are on air at the same times, as one candidate."""
        for first, second in itertools.combinations(sorted(candidates, key=lambda c: c.low_hz), 2):
            low, high = first.low_hz, max(first.high_hz, second.high_hz)
            if not 22_000 <= high - low <= 260_000 or second.low_hz - first.high_hz > GAP_HZ:
                continue
            if any(
                min(c.high_hz, high) - max(c.low_hz, low) > 0.85 * (high - low) for c in candidates
            ):
                continue  # the search found it whole as well
            shared = overlap_s(first.spans[:50], second.spans[:50])
            if shared < 0.5 * min(first.on_air_s, second.on_air_s):
                continue
            strong = max(first, second, key=lambda c: c.snr_db)
            # A generic FSK measurement can bridge a narrow dip between
            # two similar lobes. A thin side lobe needs a known frame.
            adjacent = (
                high - low >= 40_000
                and 0 <= second.low_hz - first.high_hz <= 0.1 * (high - low)
                and 0.5 <= first.width_hz / second.width_hz <= 2
                and shared >= 0.9 * max(first.on_air_s, second.on_air_s)
            )
            whole = replace(strong, id=-1, low_hz=low, high_hz=high, centre_hz=(low + high) // 2)
            yield whole, adjacent


# Sigfox

FRAME_TYPES = (
    *(0x06B, 0x08D, 0x35F, 0x611, 0x94C),
    *(0x6E0, 0x0D2, 0x598, 0x6BF, 0x971),
    *(0x034, 0x302, 0x5A3, 0x72C, 0x997),
)
SIGFOX_STARTS = tuple(_bits("10" * 6 + f"{kind:012b}") for kind in FRAME_TYPES)


class Sigfox:
    """An uplink frame: a line 100 or 600 Hz wide whose phase turns by half a circle, with a known start."""

    name = "sigfox"
    version = 1
    scope: Literal["channel"] = "channel"
    types = ("sigfox",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"rate": Fact("Bd", 100, 600), "frames": Fact("", 1, 1000)}

    def wants(self, candidate: Candidate) -> bool:
        return candidate.width_hz <= 8_000

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]:
        for baud in (100, 600):
            count, quality = self._count(subject, baud)
            if count:
                facts: dict[str, FactValue] = {"rate": baud, "frames": count, "carries": "data"}
                yield Evidence("sigfox", Certainty.MEASURED, min(1.0, 2 * (quality - 0.5)), facts)
                return

    def _count(self, subject: Channel, baud: int) -> tuple[int, float]:
        """How many frames start with a known frame type, and how clean the phase steps are."""
        rate = subject.rate_hz
        size = 1024 if baud == 100 else 256
        _, _, waterfall = signal.stft(
            subject.iq, rate, "hann", size, size // 2, return_onesided=False, boundary=None
        )
        rows = max(1, round(0.4 * 2 * rate / size * 100 / baud))
        wide = max(1, round(baud * size / rate))
        power = ndimage.uniform_filter(np.abs(waterfall) ** 2, (wide, rows), mode="wrap")
        middle = float(np.median(power))
        best = np.argmax(power, axis=0)
        level = power[best, np.arange(best.size)]
        frames, quality = 0, 0.0
        for _ in range(6):
            top = int(np.argmax(level))
            if level[top] < 4 * middle:
                break
            reach = round(2.4 * 2 * rate / size * 100 / baud)
            hz = float(np.fft.fftfreq(size, 1 / rate)[best[top]])
            a = max(0, (top - reach) * size // 2)
            part = subject.iq[a : (top + reach) * size // 2]
            clean = self._starts_known(part, hz, rate, baud)
            if clean > 0.5:
                frames, quality = frames + 1, max(quality, clean)
            level[max(0, top - reach // 2) : top + reach // 2] = 0
        return frames, quality

    @staticmethod
    def _starts_known(iq: NDArray[np.complex64], hz: float, rate_hz: int, baud: int) -> float:
        """How clean the phase steps are, 0 to 1, or 0 when no known start is found."""
        n = np.arange(iq.size)
        base = iq * np.exp(-2j * np.pi * ((hz / rate_hz * n) % 1.0))
        # ten samples a symbol, which need not be a whole number of samples before
        total = np.concatenate([[0], np.cumsum(base, dtype=np.complex128)])
        edges = np.arange(0, base.size, rate_hz / (baud * 10))
        base = np.diff(np.interp(edges, np.arange(total.size), total))
        if base.size < 400:
            return 0.0
        strength = ndimage.uniform_filter1d(np.abs(base) ** 2, 100)
        near = np.flatnonzero(strength > 0.5 * strength.max())
        base = base[max(0, near[0] - 60) : near[-1] + 60]
        # squaring takes the phase steps out and leaves a line at twice the remaining error in frequency
        size = 1 << 15
        spectrum = np.abs(fft.fft(base**2, size))
        freqs = np.fft.fftfreq(size, 1 / (baud * 10))
        spectrum[np.abs(freqs) > 0.7 * baud] = 0
        error = float(freqs[int(np.argmax(spectrum))]) / 2
        base = base * np.exp(-2j * np.pi * error / (baud * 10) * np.arange(base.size))
        base = np.convolve(base, np.ones(8) / 8, "same")
        turn = np.real(base[10:] * np.conj(base[:-10]))
        turn = turn[: turn.size // 10 * 10].reshape(-1, 10)
        phase = int(np.argmax(np.abs(turn).mean(axis=0)))
        steps_ = turn[:, phase]
        for bits in ((steps_ > 0).astype(np.uint8), (steps_ <= 0).astype(np.uint8)):
            for start in SIGFOX_STARTS:
                for at in _find(bits, start, 0):
                    symbols = np.abs(steps_[at - start.size : at + 60])
                    return float(max(0.0, 1 - symbols.std() / symbols.mean()))
        return 0.0


DETECTORS = (ShortRange(), SplitShortRange(), Sigfox())
