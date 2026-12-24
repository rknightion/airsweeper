"""Low-power devices: Sigfox, Z-Wave, wireless M-Bus, Delta Dore X3D, smart meter Zigbee, plain on-off and FSK devices,
and an unnamed data link.

Z-Wave follows ITU-T G.9959 (01/2015). Wireless M-Bus follows EN 13757-4 as set out in the Texas Instruments notes
SWRA234 (modes S and T) and SWRA522 (mode C). The Sigfox uplink follows draft-zuniga-lpwan-sigfox-system-description and
the frame types and replica codes that the renard project published. X3D follows the notes in rtl_433's
deltadore_x3d.c; its maker publishes nothing. Smart meter Zigbee follows annex D.12 of the Zigbee specification
(05-3474-23). The on-off device uses the timing of the PT2262 and
EV1527 encoder chips, and the FSK device the default framing of HopeRF RFM modules (preamble AA, sync word 2D D4).
RAMSES II uses the Evohome protocol wiki and the framing notes for Honeywell CM921. Toyota-type TPMS uses
the published rtl_433 protocol description for Pacific PMV-C210. Si443x follows Silicon Labs AN440 and RadioHead
RH_RF22. The unnamed telemetry format is empirical, with CRC-8/MAXIM-DOW from the RevEng catalogue.
The paired 19.2 kBd format uses CRC-16/IBM-3740 from the RevEng catalogue.
E9CA uses the CC1101 packet format with a repeated sync word.
The 23 kBd hopping format has Si443x sync and CRC-16/ARC. The V.23 tones follow ITU-T V.23 and the
serial frame uses CRC-16/KERMIT. Both reflected CRCs follow the RevEng catalogue. The 2400 baud
meter format follows EN 13757-4 format A with mode N sync. These layouts identify no product.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial

import numpy as np

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, fm, gfsk, random_bits

METER_ID = "10203040"
THREE_OF_SIX = (22, 13, 14, 11, 28, 25, 26, 19, 44, 37, 38, 35, 52, 49, 50, 41)

type Burst = Callable[[np.random.Generator], IQ]


def _bits(data: Sequence[int]) -> Bits:
    return np.unpackbits(np.array(data, np.uint8))


def _text(pattern: str) -> Bits:
    return np.array([int(c) for c in pattern], np.uint8)


def repeat(
    rng: np.random.Generator,
    seconds: float,
    rate_hz: float,
    burst: Burst,
    pause_s: tuple[float, float],
) -> IQ:
    """Bursts with random pauses. The first starts almost at once, so that a short recording holds a whole one."""
    out = np.zeros(round(seconds * rate_hz), np.complex64)
    at = round(0.05 * rate_hz)
    while at < out.size:
        iq = burst(rng)[: out.size - at]
        out[at : at + iq.size] = iq
        at += iq.size + round(rng.uniform(*pause_s) * rate_hz)
    return out


# Wireless M-Bus


def _mbus_crc(block: Sequence[int]) -> list[int]:
    value = crc(_bits(block), 0x3D65, 16) ^ 0xFFFF
    return [value >> 8, value & 0xFF]


def mbus_format_b(payload: list[int]) -> list[int]:
    """Include the length byte and a CRC for each non-empty block."""
    size = len(payload) + (3 if len(payload) <= 125 else 5)
    first = [size - 1, *payload[:125]]
    out = first + _mbus_crc(first)
    if more := payload[125:]:
        out.extend(more + _mbus_crc(more))
    return out


def mbus_frame(rng: np.random.Generator, layout: str) -> list[int]:
    """An encrypted meter reading (OMS security mode 5) in frame format A or B."""
    maker = [ord(c) - 64 for c in "TST"]
    maker_code = maker[0] << 10 | maker[1] << 5 | maker[2]
    blocks = int(rng.integers(1, 4))
    head = [0x44, maker_code & 0xFF, maker_code >> 8]
    head += [int(METER_ID[i : i + 2], 16) for i in (6, 4, 2, 0)] + [1, 7]
    body = [0x7A, int(rng.integers(256)), 0, blocks << 4, 5]
    body += rng.integers(0, 256, 16 * blocks).tolist()
    if layout == "B":
        return mbus_format_b(head + body)
    first = [len(head) + len(body), *head]
    out = first + _mbus_crc(first)
    for start in range(0, len(body), 16):
        out += body[start : start + 16] + _mbus_crc(body[start : start + 16])
    return out


def mbus_chips(rng: np.random.Generator, mode: str, layout: str = "A") -> Bits:
    frame = mbus_frame(rng, layout if mode == "C" else "A")
    if mode == "T":
        coded = [bits_of(THREE_OF_SIX[n], 6) for byte in frame for n in (byte >> 4, byte & 15)]
        return np.concatenate([_text("01" * 19 + "0000111101"), *coded, _text("0101")])
    if mode == "C":
        start = [0x55] * 4 + [0x54, 0x3D, 0x54, 0xCD if layout == "A" else 0x3D]
        return _bits(start + frame)
    data = _bits(frame)
    halves = np.stack([1 - data, data], axis=1).ravel()
    return np.concatenate([_text("01" * 15 + "000111011010010110"), halves, _text("0101")])


def mbus_burst(rng: np.random.Generator, modes: tuple[str, ...], sps: int, baud: float) -> IQ:
    mode, layout = str(rng.choice(modes)), str(rng.choice(["A", "B"]))
    deviation = 45_000 if mode == "C" else 50_000
    return gfsk(
        mbus_chips(rng, mode, layout), sps, sps * baud, deviation, 0.0 if mode == "S" else 0.5
    )


def wmbus(modes: tuple[str, ...]) -> Generator:
    slow = modes == ("S",)
    baud, sps = (32_768, 24) if slow else (100_000, 8)
    return _generator(
        "wmbus",
        baud * sps,
        190_000 if slow else 160_000,
        (868_300_000, 868_300_000) if slow else (868_950_000, 868_950_000),
        partial(mbus_burst, modes=modes, sps=sps, baud=baud),
        (0.2, 0.5),
        markers=("TST", METER_ID),
    )


# Z-Wave


def zwave_frame(home: Sequence[int], header: int, body: Sequence[int], rate: str) -> list[int]:
    """MAC frame from node 1 to node 5: singlecast (header type 1) or acknowledgement (3)."""
    check = 2 if rate == "R3" else 1
    frame = [*home, 1, 0x40 | header, 0x01, 10 + len(body) - 1 + check, 5, *body]
    frame[7] = len(frame) + check
    if rate == "R3":
        value = crc(_bits(frame), 0x1021, 16, 0x1D0F)
        return [*frame, value >> 8, value & 0xFF]
    total = 0xFF
    for byte in frame:
        total ^= byte
    return [*frame, total]


def zwave_burst(rng: np.random.Generator, rate: str, *, bad_check: bool = False) -> IQ:
    """A command and its acknowledgement, 1 ms later."""
    home = rng.integers(0xC0, 0x100, 4).tolist()
    command = [0x9F, 0x03, *rng.integers(0, 256, int(rng.integers(12, 30))).tolist()]
    baud, deviation, bt, preamble = {
        "R1": (19_200, 20_000, 0.0, 10),
        "R2": (40_000, 20_000, 0.0, 10),
        "R3": (100_000, 29_000, 0.6, 40),
    }[rate]
    sps = ZWAVE_RATE[rate] // baud
    parts = []
    for header, body in ((1, command), (3, [])):
        bits = _bits([0x55] * preamble + [0xF0, *zwave_frame(home, header, body, rate)])
        if bad_check:
            bits[-1] ^= 1
        upper = 1 - bits  # G.9959 sends a 0 on the upper frequency
        if rate == "R1":
            # a 0 rises and a 1 falls; the frame ends with eight symbols that do neither
            upper = np.concatenate(
                [np.stack([bits, upper], axis=1).ravel(), np.zeros(16, np.uint8)]
            )
        parts += [gfsk(upper, sps, sps * baud, deviation, bt)]
        parts += [np.zeros(round(0.001 * sps * baud), np.complex64)]
    return np.concatenate(parts)


ZWAVE_RATE = {"R1": 384_000, "R2": 400_000, "R3": 800_000}


def zwave(rate: str) -> Generator:
    width, hz = {
        "R1": (69_000, 868_420_000),
        "R2": (84_000, 868_400_000),
        "R3": (105_000, 869_850_000),
    }[rate]
    return _generator(
        "zwave", ZWAVE_RATE[rate], width, (hz, hz), partial(zwave_burst, rate=rate), (0.1, 0.4)
    )


# Delta Dore X3D

X3D_DEVICE = 0x5A17C3


def ccitt_whitened(data: Sequence[int]) -> list[int]:
    """Each byte XOR the low eight bits of a nine-bit register (x^9 + x^5 + 1, all ones), first bit out on top."""
    key, out = 0x1FF, []
    for byte in data:
        out.append(byte ^ int(f"{key & 0xFF:08b}"[::-1], 2))
        for _ in range(8):
            key = key >> 1 | ((key ^ key >> 5) & 1) << 8
    return out


def x3d_frame(rng: np.random.Generator, message: int) -> list[int]:
    """A frame of one kind: 0 from a sensor, with a temperature, 1 standard, 2 setup, 3 beacon."""
    device = [X3D_DEVICE >> shift & 0xFF for shift in (0, 8, 16)] + [int(rng.integers(256))]
    body = (
        [0x98, 0x00, 0x08, 0x00, *rng.integers(0, 256, 2).tolist()] if message == 0 else [0, 0, 0]
    )
    head = [*device, *body, *rng.integers(0, 256, 2).tolist()]
    check = -sum(head) & 0xFFFF
    head += [check >> 8, check & 0xFF]
    load = rng.integers(0, 256, 14).tolist() if message == 1 else []
    flags = 0 if load else 0x20
    frame = [0, 0xFF, int(rng.integers(256)), message, flags | len(head) & 0x1F, *head, *load]
    frame[0] = len(frame) + 2
    value = crc(_bits(frame), 0x1021, 16)
    return [*frame, value >> 8, value & 0xFF]


def x3d_burst(rng: np.random.Generator, messages: tuple[int, ...]) -> IQ:
    frame = x3d_frame(rng, int(rng.choice(messages)))
    bits = _bits([0xAA] * 4 + [0x81, 0x69, 0x96, 0x7E, *ccitt_whitened(frame)])
    return gfsk(bits, 20, 800_000, 80_000, 0.0)


def x3d(messages: tuple[int, ...] = (0, 1, 2, 3)) -> Generator:
    return _generator(
        "x3d",
        800_000,
        220_000,
        (868_950_000, 868_950_000),
        partial(x3d_burst, messages=messages),
        (0.1, 0.3),
        markers=(str(X3D_DEVICE), f"{X3D_DEVICE:X}"),
    )


# Smart meter Zigbee


def zigbee_burst(
    rng: np.random.Generator,
    deviation_hz: float,
    marker: int,
    *,
    checked: bool = False,
    bad: bool = False,
    mac: bytes | None = None,
) -> IQ:
    """A frame. Its contents are encrypted and whitened, so random bits stand for them."""
    length = 127 if checked else int(rng.integers(50, 102))
    if mac is not None:
        length = len(mac) + 2
    head = [0x55] * 8 + [marker >> 8, marker & 0xFF, 0x18, length]
    payload = random_bits(rng, 8 * length)
    if checked:
        if mac is not None:
            payload[:-16] = np.unpackbits(np.frombuffer(mac, dtype=np.uint8), bitorder="little")
        # Transmission order. The FCS runs over the invented body alone.
        payload[-16:] = bits_of(crc(payload[:-16], 0x1021, 16) ^ int(bad), 16)
        state = 0x1FF
        for i in range(payload.size):
            feedback = (state ^ (state >> 5)) & 1
            payload[i] ^= feedback
            state = (state >> 1) | (feedback << 8)
    bits = np.concatenate([_bits(head), payload])
    return gfsk(bits, 8, 800_000, deviation_hz, 0.5)


def zigbee(
    hz: int = 867_250_000,
    index: float = 0.7,
    marker: int = 0x904E,
    *,
    checked: bool = False,
    bad: bool = False,
) -> Generator:
    return _generator(
        "zigbee-subghz",
        800_000,
        150_000,
        (hz, hz),
        partial(zigbee_burst, deviation_hz=index * 50_000, marker=marker, checked=checked, bad=bad),
        (0.1, 0.4),
    )


# Sigfox

FRAME_TYPES = (
    (0x06B, 0x08D, 0x35F, 0x611, 0x94C),
    (0x6E0, 0x0D2, 0x598, 0x6BF, 0x971),
    (0x034, 0x302, 0x5A3, 0x72C, 0x997),
)
CONTENT_BYTES = (8, 9, 12, 16, 20)


def sigfox_bits(content: Bits, kind: int, copy: int) -> Bits:
    """Preamble, frame type, content and CRC. The second and third copies go through a convolutional code."""
    checked = np.concatenate([content, bits_of(crc(content, 0x1021, 16) ^ 0xFFFF, 16)])
    padded = np.concatenate([np.zeros(2, np.uint8), checked])
    coded = {
        0: checked,
        1: checked ^ padded[1:-1] ^ padded[:-2],
        2: checked ^ padded[:-2],
    }[copy]
    return np.concatenate([_text("10" * 10), bits_of(FRAME_TYPES[copy][kind], 12), coded])


def sigfox_wave(rng: np.random.Generator, seconds: float, baud: int, kinds: tuple[int, ...]) -> IQ:
    """Three copies. A real device hops within 192 kHz between them; here they stay on one frequency."""
    rate, sps = baud * 40, 40
    kind = int(rng.choice(kinds))
    content = random_bits(rng, 8 * CONTENT_BYTES[kind])
    out = np.zeros(round(seconds * rate), np.complex64)
    at = round(0.05 * rate)
    copy = 0
    while at < out.size:
        bits = sigfox_bits(content, kind, copy % 3)
        # differential: a 0 turns the phase over, a 1 keeps it
        signs = np.cumprod(np.concatenate([[1], np.where(bits == 0, -1, 1)]))
        # the carrier dips to nothing while the phase turns, which keeps the signal narrow
        dip = np.abs(np.cos(2 * np.pi * (np.arange(sps // 2) + 0.5) / sps))
        wave = np.repeat(signs.astype(float), sps)
        for i in np.flatnonzero(np.diff(signs)) + 1:
            wave[i * sps - sps // 4 : i * sps + sps // 4] *= dip
        wave[: sps // 4] *= dip[sps // 4 :]
        wave[-(sps // 4) :] *= dip[: sps // 4]
        part = wave[: out.size - at]
        out[at : at + part.size] = part
        at += wave.size + round(0.5 * rate)
        copy += 1
    return out


# Devices without a public standard


def ook_wave(rng: np.random.Generator, seconds: float) -> IQ:
    """A 24-bit code with one and three part pulses, sent eight times for each press of the button."""
    rate = 100_000
    unit_samples = int(rng.integers(30, 50))
    out = np.zeros(round(seconds * rate), np.complex64)
    at = round(0.05 * rate)
    while at < out.size:
        code = [*random_bits(rng, 24).tolist()]
        code[:2] = [0, 1]
        packet = np.concatenate(
            [np.repeat([1, 0], [3, 1] if bit else [1, 3]) for bit in code]
            + [np.repeat([1, 0], [1, 31])]
        )
        press = np.repeat(np.tile(packet, 8), unit_samples)[: out.size - at].astype(np.float64)
        # transmitters switch in some tens of microseconds, not at once
        out[at : at + press.size] = np.convolve(press, np.ones(5) / 5, "same")
        at += press.size + round(rng.uniform(0.2, 0.5) * rate)
    return out


# Packet formats. Only the modulation and frame structure matter here.


def ramses(
    rng: np.random.Generator,
    *,
    header: int = 0x18,
    payload: int = 8,
    variant: bool = False,
    bad: bool = False,
    bad_length: bool = False,
) -> IQ:
    """Serial bytes, one Manchester-coded nibble in each."""
    # Bytes before the length, excluding the header. Each parameter adds one.
    fields = (11, 5, 8, 8)[header >> 2 & 3] + (header & 3).bit_count()
    body = [header | (0x80 if variant else 0), *rng.bytes(fields), payload, *rng.bytes(payload)]
    if bad_length:
        # Wrong length, but the last opcode byte looks like a valid length.
        body[fields : fields + 2] = [payload + 1, payload - 1]
    body.append((int(variant) - sum(body) + int(bad)) % 256)
    data = _bits(body)
    encoded = np.packbits(np.column_stack((1 - data, data)).ravel())
    sent = [0x55] * 4 + [0xFF, 0, 0x33, 0x55, 0x53, *encoded.tolist(), 0x35, 0x55, 0x55]
    serial = np.pad(_bits(sent).reshape(-1, 8)[:, ::-1], ((0, 0), (1, 1)), constant_values=(0, 1))
    return gfsk(serial.ravel(), 12, 460_800, 46_000, 0)


def toyota(
    rng: np.random.Generator, *, bad: bool = False, inverse: bool = True, shared: bool = False
) -> IQ:
    """Differential Manchester with a transition at each bit boundary."""
    value = int(rng.integers(80, 180))
    body = [
        *rng.bytes(4),
        128 | value >> 1,
        (value & 1) << 7 | 30,
        0,
        value ^ (255 if inverse else 0),
    ]
    check = crc(_bits(body), 7, 8, 128) ^ int(bad)
    # At 20 kchip/s the first data chip completes the sync word.
    chips = _text("010110101001111" if shared else "010101101010011110").tolist()
    for bit in _bits([*body, check]):
        first = 1 - chips[-1]
        chips.extend((first, first if bit else 1 - first))
    if shared:
        chips.extend([1 - chips[-1]] * 2)
        wave = gfsk(np.array(chips, np.uint8), 24, 480_000, 25_000, 0)
        ramp = np.linspace(0, 1, 24)
        wave[:24] *= ramp
        wave[-24:] *= ramp[::-1]
        return wave
    chips.extend([1 - chips[-1]] * 2 + [0, 1, 0, 1])
    return gfsk(np.array(chips, np.uint8), 24, 461_520, 30_000, 0)


def si443x(
    rng: np.random.Generator,
    *,
    baud: int = 9600,
    length: bool = True,
    bad: bool = False,
    payload: int = 24,
) -> IQ:
    """Si443x with RadioHead headers, or a fixed length known to the receiver."""
    body = [*rng.bytes(4), payload if length else 255, *rng.bytes(payload)]
    return gfsk(si443x_bits(body, bad), 480_000 // baud, 480_000, 40_000, 0)


def si443x_bits(body: Sequence[int], bad: bool = False) -> Bits:
    check = crc(_bits(body), 0x8005, 16) ^ int(bad)
    return _bits([0xAA] * 6 + [0x2D, 0xD4, *body, check >> 8, check & 255])


def paired_packet(
    rng: np.random.Generator, *, bad: bool = False, length: int = 42, lead: bool = True
) -> IQ:
    """A size byte, 40 invented body bytes and a little-endian check."""
    body = _bits([length, *rng.bytes(40)])
    check = crc(body, 0x1021, 16, 0xFFFF) ^ int(bad)
    preamble = _bits([0xAA] * 5) if lead else random_bits(rng, 40)
    bits = np.concatenate([preamble, random_bits(rng, 24), body, _bits([check & 255, check >> 8])])
    return gfsk(bits, 20, 384_000, 36_000, 0)


def telemetry(rng: np.random.Generator, *, bad: bool = False, sequence: int | None = None) -> IQ:
    """Lower tone, Manchester data and a reflected CRC-8/MAXIM-DOW."""
    body = list(rng.bytes(7))
    if sequence is not None:
        body[2] = (body[2] & 0xC7) | (sequence % 8) << 3
    reflected = _bits(body).reshape(-1, 8)[:, ::-1].ravel()
    check = bits_of(crc(reflected, 0x31, 8) ^ int(bad), 8)[::-1]
    bits = np.concatenate([_bits([255, 255, 170, *body]), check, np.ones(7, np.uint8)])
    chips = np.pad(np.column_stack((bits, 1 - bits)).ravel(), (107, 2))
    return gfsk(chips, 160, 387_240, 30_000, 0)


def telemetry_series(rng: np.random.Generator, seconds: float, *, step: int = 1) -> IQ:
    """One burst per period with a rolling three-bit sequence count."""
    rate = 387_240
    out = np.zeros(round(seconds * rate), np.complex64)
    sequence = int(rng.integers(8))
    for start in range(round(0.05 * rate), out.size, round(3.538 * rate)):
        wave = telemetry(rng, sequence=sequence)[: out.size - start]
        out[start : start + wave.size] = wave
        sequence += step
    return out


def _cc_body(rng: np.random.Generator, bad: bool, payload: int) -> list[int]:
    body = [payload, *rng.bytes(payload)]
    check = crc(_bits(body), 0x8005, 16, 0xFFFF) ^ int(bad)
    frame = [*body, check >> 8, check & 255]
    mask = [int(f"{v:08b}"[::-1], 2) for v in ccitt_whitened([0] * len(frame))]
    return [v ^ m for v, m in zip(frame, mask, strict=True)]


def pattern(rng: np.random.Generator, *, bad: bool = False) -> IQ:
    data = random_bits(rng, 128)
    data[:16] = _bits([0x25, 0x04])
    seq = int(rng.integers(16))
    data[24:28] = bits_of(seq, 4)
    data[23] = int(seq % 4 == 3) ^ int(bad)
    data[30:32] = bits_of((seq + 1) % 4, 2)
    bits = np.concatenate([_bits([0x55] * 4), data])
    return gfsk(bits, 5, 500_000, 46_000, 0.5)


def paired_slow(rng: np.random.Generator, *, bad: bool = False, lead: bool = True) -> IQ:
    body = list(rng.bytes(11))
    lead_bits = _bits([0xAA] * 3) if lead else random_bits(rng, 24)
    bits = np.concatenate([lead_bits, _bits([0x2D, 0xD4, *body, (sum(body) % 256) ^ int(bad)])])
    return gfsk(bits, 160, 384_000, 63_500, 0)


def mbus_n_b(
    rng: np.random.Generator, *, bad: bool = False, baud: int = 2400, size: int = 42
) -> IQ:
    if size in (129, 130):
        raise ValueError("no room for format B data and both CRCs")
    frame = mbus_format_b(list(rng.bytes(size - (3 if size <= 128 else 5))))
    frame[-1] ^= int(bad)
    bits = _bits([0x55] * 5 + [0xF6, 0x72, *frame])
    return gfsk(bits, 48_000 // baud, 48_000, baud, 0)


def cc_fast(
    rng: np.random.Generator,
    *,
    bad: bool = False,
    payload: int = 39,
    repeated: bool = True,
    training: bool = False,
    extra: bool = False,
) -> IQ:
    sync = [0xAA, 0xAA] if training else list(rng.bytes(2))
    bits = _bits(
        [0xAA] * 6
        + sync
        + (sync if repeated else [sync[0] ^ 1, sync[1]])
        + _cc_body(rng, bad, payload)
        + (list(rng.bytes(6)) if extra else [])
    )
    return gfsk(bits, 5, 384_000, 38_400, 0.5)


def e9ca(rng: np.random.Generator, *, bad: bool = False, payload: int = 23) -> IQ:
    coded = _cc_body(rng, bad, payload)
    bits = _bits([0xAA] * 6 + [0xE9, 0xCA] * 2 + coded)
    return gfsk(bits, 24, 240_000, 20_000, 0.5)


def _low_first(body: Sequence[int], polynomial: int, bad: bool) -> list[int]:
    reversed_bits = _bits(body).reshape(-1, 8)[:, ::-1].ravel()
    value = crc(reversed_bits, polynomial, 16)
    check = int(f"{value:016b}"[::-1], 2) ^ int(bad)
    return [check & 255, check >> 8]


def hopper_bits(header: Sequence[int], body: Sequence[int], bad: bool = False) -> Bits:
    return _bits([*header, *body, *_low_first(body, 0x8005, bad)])


def hopper_packet(
    rng: np.random.Generator,
    *,
    bad: bool = False,
    length: int = 64,
    stuck_low: bool = False,
    uninterrupted: bool = False,
) -> IQ:
    """One hop with a long low tone, sometimes interrupted by a single high symbol."""
    body = [*rng.bytes(3), *([0] * 55)]
    if not uninterrupted:
        body[17] = 1
    if stuck_low:
        body = [0] * 58
    packet = hopper_bits([*rng.bytes(3), length], body, bad)
    bits = np.concatenate([_bits([0xAA] * 8 + [0x2D, 0xD4]), packet])
    return gfsk(bits, 8, 184_000, 11_500, 0)


def mbus_2400(
    rng: np.random.Generator,
    *,
    bad: bool = False,
    damage_last: bool = False,
    length: int = 51,
    short: bool = False,
) -> IQ:
    head = [length, *rng.bytes(9)]
    frame = head + _mbus_crc(head)
    frame[-1] ^= int(bad)
    body = list(rng.bytes(length - 9))
    for start in range(0, len(body), 16):
        block = body[start : start + 16]
        frame += block + _mbus_crc(block)
    frame[-1] ^= int(damage_last)
    bits = _bits([0x55] * (2 if short else 6) + [0xF6, 0x8D, *frame])
    return gfsk(bits, 20, 48_000, 2350, 0)


def v23_bits(body: Sequence[int], bad: bool = False) -> Bits:
    frame = [1, *body, *_low_first(body, 0x1021, bad)]
    bits = [1] * 30
    for byte in frame:
        bits.extend([0, *bits_of(byte, 8)[::-1], 1])
    return np.array(bits + [1] * 10, np.uint8)


def v23(rng: np.random.Generator, *, bad: bool = False, payload: int = 12) -> IQ:
    tone = np.repeat(np.where(v23_bits(list(rng.bytes(payload)), bad), 1300.0, 2100.0), 40)
    audio = np.sin(2 * np.pi * np.cumsum(tone) / 48_000)
    return fm(1500 * audio, 48_000)


def fsk_burst(rng: np.random.Generator) -> IQ:
    """One packet, three times over."""
    payload = rng.integers(0, 256, int(rng.integers(12, 25))).tolist()
    frame = [len(payload), *payload]
    value = crc(_bits(frame), 0x1021, 16, 0xFFFF)
    bits = _bits([0xAA] * 5 + [0x2D, 0xD4, *frame, value >> 8, value & 0xFF])
    one = gfsk(bits, 20, 384_000, 20_000, 0.5)
    return np.concatenate([one, np.zeros(11_520, np.complex64)] * 3)


def data_wave(rng: np.random.Generator, seconds: float) -> IQ:
    """A steady 2-level link of scrambled bits, with no framing that anybody would know."""
    return gfsk(random_bits(rng, round(seconds * 19_200)), 5, 96_000, 5_000, 0.5)


def _generator(
    type_id: str,
    rate_hz: float,
    width_hz: float,
    band_hz: tuple[int, int],
    burst: Burst,
    pause_s: tuple[float, float],
    markers: tuple[str, ...] = (),
) -> Generator:
    return Generator(
        type_id,
        rate_hz,
        width_hz,
        band_hz,
        partial(repeat, rate_hz=rate_hz, burst=burst, pause_s=pause_s),
        min_seconds=1.0,
        markers=markers,
    )


def sigfox(baud: int, kinds: tuple[int, ...]) -> Generator:
    return Generator(
        "sigfox",
        baud * 40,
        2.8 * baud,  # 99% of the power; the main lobe alone is about one baud wide
        (868_034_000, 868_226_000),
        partial(sigfox_wave, baud=baud, kinds=kinds),
        min_seconds=2.5,
    )


GENERATORS = (
    sigfox(100, (0, 1, 2, 3, 4)),
    zwave("R3"),
    wmbus(("T", "C")),
    x3d(),
    _generator("ramses2", 460_800, 150_000, (868_300_000, 868_300_000), ramses, (0.2, 0.4)),
    _generator("toyota-tpms", 461_520, 100_000, (433_920_000, 433_920_000), toyota, (0.2, 0.4)),
    _generator(
        "paired-fsk", 384_000, 100_000, (433_500_000, 434_500_000), paired_packet, (0.2, 0.4)
    ),
    _generator(
        "paired-2400", 384_000, 135_000, (868_100_000, 868_500_000), paired_slow, (0.2, 0.4)
    ),
    _generator("fsk-2504", 500_000, 180_000, (433_400_000, 434_000_000), pattern, (0.2, 0.4)),
    _generator("cc-76800", 384_000, 155_000, (868_100_000, 868_500_000), cc_fast, (0.2, 0.4)),
    _generator("mbus-n-b", 48_000, 10_000, (169_400_000, 169_475_000), mbus_n_b, (0.3, 0.5)),
    _generator("si443x", 480_000, 105_000, (434_200_000, 434_200_000), si443x, (0.2, 0.4)),
    Generator("telemetry-crc8", 387_240, 75_000, (433_916_000, 433_916_000), telemetry_series),
    _generator("e9ca", 240_000, 55_000, (868_300_000, 868_300_000), e9ca, (0.2, 0.4)),
    Generator(
        "fhss-23000",
        184_000,
        45_000,
        (865_050_000, 867_900_000),
        partial(repeat, rate_hz=184_000, burst=hopper_packet, pause_s=(0.3, 0.5)),
        raster_hz=50_000,
    ),
    _generator("mbus-2400", 48_000, 9_000, (169_400_000, 169_475_000), mbus_2400, (0.2, 0.4)),
    _generator("v23-kermit", 48_000, 8_000, (450_000_000, 460_000_000), v23, (0.2, 0.4)),
    zigbee(),
    Generator("ook-device", 100_000, 11_000, (433_100_000, 434_700_000), ook_wave),
    _generator("fsk-device", 384_000, 55_000, (433_200_000, 434_600_000), fsk_burst, (0.2, 0.4)),
    Generator("data", 96_000, 21_000, (450_000_000, 460_000_000), data_wave),
)


def knx(*, bad: bool = False) -> IQ:
    """Invented KNX RF Ready addressing with S-mode Manchester coding."""
    block = [0x94, 0x12, 0x34, 0x56, 0x78, 0x60, 0, 0x80, 0]
    first = [9 + len(block), 0x44, 0xFF, 3, 1, 2, 3, 4, 5, 6]
    frame = first + _mbus_crc(first) + block + _mbus_crc(block)
    frame[-1] ^= int(bad)
    data = _bits(frame)
    bits = np.concatenate(
        [
            _text("01" * 20 + "000111011010010110"),
            np.stack([1 - data, data], axis=1).ravel(),
            _text("0101"),
        ]
    )
    return gfsk(bits, 16, 32768 * 16, 50000, 0)


def erp1(*, legacy: bool = False, bad: bool = False) -> IQ:
    """EnOcean ERP1 v1.2 sections 1.7 to 1.9 and 4.3. A four-byte telegram."""
    packet = [0xA5, 16, 32, 48, 64, 1, 2, 3, 4, 0 if legacy else 128]
    check = sum(packet) & 255 if legacy else crc(_bits(packet), 7, 8)
    packet.append(check ^ int(bad))
    bits = "101010101001"
    for index, byte in enumerate(packet):
        word = f"{byte:08b}"
        bits += word[:3] + str(1 - int(word[2])) + word[3:6] + str(1 - int(word[5])) + word[6:]
        bits += "10" if index == len(packet) - 1 else "01"
    return np.repeat(1 - _text(bits), 4).astype(np.complex64)
