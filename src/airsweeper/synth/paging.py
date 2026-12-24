"""POCSAG, FLEX and ERMES paging.

POCSAG is ITU-R M.584-2 annex 1, sent at 4.5 kHz either side with a 1 on the lower frequency. The outline of a FLEX
frame is M.584-2 annex 2. Its sync codes and the order of its bits are as the open source receivers GNU Radio and
multimon-ng read them, because the standard (ARIB RCR STD-43) is not free. ERMES is ETS 300 133-4.

Two things in FLEX are stand-ins: the pattern of the second sync, sent here as reversals, and the meaning of most of
the words. The code words, their checks and their interleaving are real.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from scipy import signal

from airsweeper.synth.base import IQ, Bits, Generator, bits_of, crc, fm, random_bits

RATE = 48_000
TEXT = "TEST1 CALL 5550142"
DIGITS = "5550143"
MARKERS = ("TEST1", "5550142", DIGITS)


def _hold(levels: NDArray[np.floating], baud: float) -> NDArray[np.float64]:
    """One level a symbol, held for its time. The rates do not divide evenly into the sample rate."""
    count = int(levels.size * RATE / baud)
    return levels[(np.arange(count) * baud / RATE).astype(int)].astype(float)


def _bch(data: Bits) -> Bits:
    """21 bits, ten check bits of the BCH(31,21) code and one for even parity (M.584-2, 1.4)."""
    word = np.concatenate([data, bits_of(crc(data, 0x369, 10), 10)])
    return np.append(word, word.sum() % 2).astype(np.uint8)


def _characters(text: str) -> Bits:
    """Seven bits a character, lowest first."""
    return np.array([(ord(c) >> k) & 1 for c in text for k in range(7)], np.uint8)


def _pad(bits: Bits, size: int) -> Bits:
    return np.concatenate([bits, np.zeros(-bits.size % size, np.uint8)])


# POCSAG

POCSAG_SYNC = 0x7CD215D8
POCSAG_IDLE = 0x7A89C197


def _pocsag_message(rng: np.random.Generator, kind: int) -> tuple[int, list[Bits]]:
    """The frame a message must start in, and its code words. Kinds: digits, text, noise."""
    if kind == 0:
        order = DIGITS + " " * (-len(DIGITS) % 5)
        codes = [12 if c == " " else int(c) for c in order]
        body = np.array([(code >> k) & 1 for code in codes for k in range(4)], np.uint8)
    else:
        noise = "".join(chr(c) for c in rng.integers(65, 91, int(rng.integers(5, 40))))
        body = _pad(_characters(TEXT if kind == 1 else noise), 20)
    pager = int(rng.integers(8, 2**21))
    function = 0 if kind == 0 else 3
    head = np.concatenate([[0], bits_of(pager >> 3, 18), bits_of(function, 2)]).astype(np.uint8)
    words = [np.concatenate([[1], part]).astype(np.uint8) for part in body.reshape(-1, 20)]
    return pager & 7, [_bch(word) for word in [head, *words]]


def _pocsag_call(rng: np.random.Generator, batches: int) -> Bits:
    idle = bits_of(POCSAG_IDLE, 32)
    words: list[Bits] = []
    kinds = [1, 0]  # the markers go first, so that every recording holds them
    while len(words) < 16 * batches - 1:
        kind = kinds.pop(0) if kinds else int(rng.integers(0, 3))
        frame, message = _pocsag_message(rng, kind)
        while len(words) % 16 // 2 != frame:
            words.append(idle)
        words += message
    words = [*words[: 16 * batches - 1], idle]
    out = [np.tile(np.array([1, 0], np.uint8), 288)]
    for k, word in enumerate(words):
        if k % 16 == 0:
            out.append(bits_of(POCSAG_SYNC, 32))
        out.append(word)
    return np.concatenate(out)


def make_pocsag(rng: np.random.Generator, seconds: float) -> IQ:
    count = round(seconds * RATE)
    baud = int(rng.choice([512, 1200, 2400]))
    out = np.zeros(count, np.complex64)
    at = int(rng.uniform(0, 0.1) * RATE)
    smooth = signal.butter(4, 3000, fs=RATE, output="sos")
    while at < count:
        batches = max(1, round(rng.uniform(1.0, 2.5) * baud / 544))
        bits = _pocsag_call(rng, batches)
        wave = signal.sosfilt(smooth, _hold(4500.0 * (1 - 2.0 * bits), baud))
        burst = fm(wave, RATE)[: count - at]
        out[at : at + burst.size] = burst
        at += burst.size + int(rng.uniform(0.3, 0.8) * RATE)
    return out


# FLEX. A 1 is the higher frequency.

FLEX_MARKER = 0x59395555
FLEX_MODES = {  # code: symbols a second, levels
    0x78F3: (1600, 2),
    0x4F97: (1600, 4),
    0x84E7: (3200, 2),
    0x215F: (3200, 4),
}


def _flex_sum(value: int) -> int:
    """Fill the lowest four bits so that all four-bit fields add up to 15 (M.584-2 annex 2, 1.4.1)."""
    total = sum((value >> k) & 15 for k in range(4, 21, 4))
    return value | (~total & 15)


def _flex_word(value: int) -> Bits:
    return _bch(bits_of(value, 21)[::-1])


def _flex_phase(rng: np.random.Generator, marked: bool = False) -> Bits:
    """The 88 words of one phase, interleaved in blocks of eight."""
    text = TEXT if marked else "".join(chr(c) for c in rng.integers(65, 91, 60))
    body = _pad(_characters("\x03" + text + "\x03" * (-(len(text) + 1) % 3)), 21).reshape(-1, 21)
    length = len(body) + 1
    values = [
        _flex_sum(2 << 10),  # one address, in word 1; its vector is in word 2
        0x8000 + int(rng.integers(1, 1_900_000)),
        _flex_sum(5 << 4 | 3 << 7 | length << 14),  # alphanumeric, from word 3
        3 << 11,  # a message in one part
    ]
    words = [_flex_word(value) for value in values] + [_bch(part) for part in body]
    while len(words) < 56:
        words.append(_flex_word(int(rng.integers(1, 2**21))))
    # idle words make plain reversals once they are interleaved
    words += [np.full(32, k % 2, np.uint8) for k in range(88 - len(words))]
    return np.stack(words).reshape(11, 8, 32).transpose(0, 2, 1).reshape(-1)


def _reversals(count: int) -> Bits:
    return (np.arange(count) % 2 == 0).astype(np.uint8)


def _flex_frame(rng: np.random.Generator, code: int, cycle: int, frame: int) -> NDArray[np.float64]:
    baud, levels = FLEX_MODES[code]
    outer = [bits_of(code, 16), bits_of(FLEX_MARKER, 32), bits_of(code ^ 0xFFFF, 16)]
    info = _flex_word(_flex_sum(cycle << 4 | frame << 8))
    head = np.concatenate([_reversals(32), *outer, _reversals(16), info])
    streams = baud // 1600
    signs = np.stack([_flex_phase(rng, k == 0) for k in range(streams)], axis=1).reshape(-1)
    size = np.full(signs.size, 4800.0)
    if levels == 4:
        inner = np.stack([_flex_phase(rng) for _ in range(streams)], axis=1).reshape(-1)
        size[inner == 1] = 1600.0
    body = np.concatenate([(2.0 * _reversals(baud // 40) - 1) * 4800, (2.0 * signs - 1) * size])
    return np.concatenate([_hold((2.0 * head - 1) * 4800, 1600), _hold(body, baud)])


def make_flex(rng: np.random.Generator, seconds: float) -> IQ:
    count = round(seconds * RATE)
    code = int(rng.choice(list(FLEX_MODES)))
    cycle, frame = int(rng.integers(0, 15)), int(rng.integers(0, 120))
    first = int(rng.integers(0, round(1.875 * RATE)))
    waves = []
    for n in range(int(seconds / 1.875) + 2):
        waves.append(_flex_frame(rng, code, cycle, (frame + n) % 128))
    wave = np.concatenate(waves)[first : first + count]
    smooth = signal.bessel(4, 3900, fs=RATE, output="sos", norm="mag")
    return fm(signal.sosfilt(smooth, wave), RATE)


# ERMES

ERMES_START = "001000100010001000100010001000" + "100010100010000010100000101010"
ERMES_HZ = np.array([-4687.5, -1562.5, 4687.5, 1562.5])  # 00, 01, 10, 11


def _ermes_words(data: Bits) -> NDArray[np.uint8]:
    """Words of 18 bits, each with the 12 check bits of clause 7."""
    rows = [np.concatenate([part, bits_of(crc(part, 0xACD, 12), 12)]) for part in data]
    return np.stack(rows)


def _ermes_batch(rng: np.random.Generator, blocks: int) -> Bits:
    plain = _ermes_words(random_bits(rng, 18 * 8).reshape(-1, 18))  # system, addresses, end
    text = random_bits(rng, 18 * 9 * blocks)
    mark = _characters(TEXT)
    text[: mark.size] = mark
    coded = _ermes_words(text.reshape(-1, 18)).reshape(blocks, 9, 30).transpose(0, 2, 1)
    start = np.array([int(c) for c in ERMES_START], np.uint8)
    return np.concatenate([start, plain.reshape(-1), coded.reshape(-1)])


def make_ermes(rng: np.random.Generator, seconds: float) -> IQ:
    count = round(seconds * RATE)
    first = int(rng.integers(0, round(0.7 * RATE)))
    place = int(rng.integers(0, 16))
    batches = []
    for n in range(place, place + int(seconds / 0.7) + 3):
        batches.append(_ermes_batch(rng, 20 if n % 16 == 15 else 16))
    pairs = np.concatenate(batches).reshape(-1, 2)
    wave = _hold(ERMES_HZ[pairs[:, 0] * 2 + pairs[:, 1]], 3125)[first : first + count]
    smooth = signal.bessel(10, 3900, fs=RATE, output="sos", norm="mag")  # clause 9.3.3
    return fm(signal.sosfilt(smooth, wave), RATE)


GENERATORS = (
    Generator(
        "pocsag",
        RATE,
        13_000,
        (153_025_000, 153_475_000),
        make_pocsag,
        min_seconds=3.0,
        markers=MARKERS,
    ),
    Generator(
        "flex",
        RATE,
        12_000,
        (929_000_000, 932_000_000),
        make_flex,
        min_seconds=2.5,
        markers=("TEST1", "5550142"),
    ),
    Generator(
        "ermes",
        RATE,
        13_000,
        (169_412_500, 169_812_500),
        make_ermes,
        min_seconds=2.5,
        markers=("TEST1", "5550142"),
    ),
)


def partial_batch(rng: np.random.Generator, *, scattered: bool) -> IQ:
    """A 2400 bit/s batch without a preamble. Eight of the 16 words pass their checks."""
    bits = _pocsag_call(rng, 1)[576:]
    words = bits[32:].reshape(16, 32)
    damaged = words[1::2] if scattered else words[8:]
    damaged[:, :2] ^= 1
    return fm(_hold(4500.0 * (1 - 2.0 * np.pad(bits, 4)), 2400), RATE)


def partial_flex(rng: np.random.Generator, *, scattered: bool) -> IQ:
    """One FLEX header and interleaved block, with four words damaged beyond repair."""
    wave = _flex_frame(rng, 0x78F3, 1, 2)
    start = (32 + 112 + 40) * 30
    end = start + 256 * 30
    symbols = wave[start:end].reshape(32, 8, 30)
    damaged = symbols[:, 1::2] if scattered else symbols[:, 4:]
    damaged[:2] *= -1
    return fm(wave[: end + 4 * 30], RATE)


def weak_batch(rng: np.random.Generator, exact: int, sync_errors: int = 0) -> IQ:
    """A clipped 512 bit/s batch with too many double errors for the normal reader."""
    words = np.stack([_bch(rng.integers(0, 2, 21, np.uint8)) for _ in range(16)])
    words[exact:, :2] ^= 1
    sync = bits_of(POCSAG_SYNC, 32)
    sync[:sync_errors] ^= 1
    bits = np.concatenate([sync, words.ravel()])
    return fm(_hold(3800.0 * (1 - 2.0 * np.pad(bits, 5)), 512), RATE)


def crossing_pages(speed: int) -> IQ:
    """Put the same complete message across the 30 and 60 second boundaries."""
    rng = np.random.default_rng(11)
    if speed:
        frame, words = _pocsag_message(rng, 1)
        idle = bits_of(POCSAG_IDLE, 32)
        offset = frame * 2
        bits = np.concatenate(
            [
                np.tile([1, 0], 288),
                bits_of(POCSAG_SYNC, 32),
                *[idle] * offset,
                *words,
                *[idle] * (16 - offset - len(words)),
            ]
        )
        wave = _hold(4500.0 * (1 - 2.0 * bits), speed)
        middle = (576 + 32 + 32 * offset + 112) / speed
    else:
        wave = _flex_frame(rng, 0x78F3, 1, 2)
        middle = 0.15
    burst = fm(wave, RATE)
    iq = np.zeros(63 * RATE, np.complex64)
    for second in (30, 60):
        if not speed and second == 60:
            # Same recipient and text, a different frame number 16 frames later.
            burst = fm(_flex_frame(np.random.default_rng(11), 0x78F3, 1, 18), RATE)
        at = round((second - middle) * RATE)
        iq[at : at + len(burst)] = burst
    return iq


def adjacent_pages(address_errors=0, text_errors=0):
    """Two identical address-only calls before a message, then checked idle."""
    frame, words = _pocsag_message(np.random.default_rng(11), 1)
    idle = bits_of(POCSAG_IDLE, 32)
    message = [word.copy() for word in words]
    message[0][:address_errors] ^= 1
    message[1][:text_errors] ^= 1
    slots = [words[0], words[0], *[idle] * (frame * 2 - 2), *message]
    assert len(slots) <= 15
    bits = np.concatenate(
        [np.tile([1, 0], 288), bits_of(POCSAG_SYNC, 32), *slots, *[idle] * (16 - len(slots))]
    )
    return fm(_hold(4500.0 * (1 - 2.0 * bits), 1200), RATE)


def continuous_pages(mode: str, seconds: int) -> tuple[IQ, list[float]]:
    """One uninterrupted transmission between two seconds of receiver noise."""
    rng = np.random.default_rng(11)
    iq = rng.standard_normal((seconds + 2) * RATE * 2, dtype="f4").view("c8")
    iq *= 0.025
    carrier = iq[RATE:-RATE]
    if mode == "pocsag":
        frame, words = _pocsag_message(np.random.default_rng(11), 1)
        idle = bits_of(POCSAG_IDLE, 32)
        batch = [idle] * 16
        batch[2 * frame : 2 * frame + len(words)] = words
        bits = np.concatenate([bits_of(POCSAG_SYNC, 32), *batch])
        wave = fm(_hold(4500 * (1 - 2.0 * bits), 1200), RATE)
        preamble = fm(_hold(4500 * np.tile([1.0, -1.0], 288), 1200), RATE)
        carrier[: preamble.size] += preamble
        start = preamble.size
        offset = (32 + 64 * frame) / 1200
    else:
        start = 0
        offset = 48 / 1600
    times = []
    while start < carrier.size:
        if mode == "flex":
            wave = fm(_flex_frame(rng, 0x78F3, 1, len(times)), RATE)
        end = min(start + wave.size, carrier.size)
        carrier[start:end] += wave[: end - start]
        if end - start == wave.size:
            times.append(1 + start / RATE + offset)
        start = end
    if seconds == 60:
        carrier *= np.linspace(1, 0.3, carrier.size, dtype="f4")
    return iq, times
