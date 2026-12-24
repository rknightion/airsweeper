"""Modes used mostly by radio amateurs: CW, RTTY, PSK31, FT8 and SSTV.

Sources: ITU-R M.1677 (Morse timing), ITU-T S.1 (ITA2 alphabet, 7.5-unit start-stop characters), the
ARRL publication of the PSK31 specification (G3PLX), "The FT4 and FT8 Communication Protocols"
(Franke, Somerville and Taylor, QEX 2020; the parity matrix as listed in ft8_lib, MIT licence) and
the SSTV Handbook (Martin and Scottie timing, VIS header).
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from scipy import signal, special

from airsweeper.synth.base import IQ, Generator, bits_of, crc, fm, unit

RATE = 12_000.0
TEXT = "CQ CQ DE TEST1 TEST1 K "

MORSE = {
    "C": "-.-.",
    "Q": "--.-",
    "D": "-..",
    "E": ".",
    "T": "-",
    "S": "...",
    "1": ".----",
    "K": "-.-",
}


def keyed(rng: np.random.Generator, seconds: float, words_a_minute: float) -> IQ:
    """Morse with the standard ratios 1:3 and 1:3:7, and edges of 5 ms."""
    pieces: list[tuple[int, int]] = []  # level, units
    for letter in TEXT:
        if letter == " ":
            pieces.append((0, 4))  # with the 3 after the letter this makes 7
            continue
        for mark in MORSE[letter]:
            pieces += [(1, 3 if mark == "-" else 1), (0, 1)]
        pieces.append((0, 2))
    levels = np.concatenate([np.full(units, level) for level, units in pieces])
    # a hand-sent message does not start with the recording
    dot = 1.2 / words_a_minute
    count = round(seconds * RATE)
    shift = rng.random() * levels.size * dot
    index = ((np.arange(count) / RATE + shift) / dot).astype(int) % levels.size
    edge = np.hanning(round(0.005 * RATE) + 2)
    gate = np.convolve(levels[index].astype(float), edge / edge.sum(), mode="same")
    return unit(gate.astype(np.complex64))


def cw(rng: np.random.Generator, seconds: float) -> IQ:
    return keyed(rng, seconds, 25.0)


LETTERS = "\0E\nA SIU\rDRJNFCKTZLWHYPQOBG\x0eMXV\x0f"  # by code, first bit sent is the lowest
FIGURES = "\x003\n- '87\r\x054\x07,!:(5+)2\x066019?&\x0e./=\x0f"
FIGURE_SHIFT, LETTER_SHIFT = 27, 31


def _teleprinter(text: str) -> list[int]:
    codes, figures = [LETTER_SHIFT], False
    for letter in text:
        if letter in LETTERS:
            if figures and letter != " ":
                codes.append(LETTER_SHIFT)
                figures = False
            codes.append(LETTERS.index(letter))
        else:
            if not figures:
                codes.append(FIGURE_SHIFT)
                figures = True
            codes.append(FIGURES.index(letter))
    return codes


def teletype(
    rng: np.random.Generator, seconds: float, baud: float = 45.45, shift_hz: float = 170.0
) -> IQ:
    """Start-stop ITA2 at 5 data bits and 1.5 stop bits, continuous phase; the mark is the upper
    tone.
    """
    halves: list[int] = []  # levels in half bits
    skip = int(rng.integers(0, len(TEXT)))
    codes = _teleprinter(TEXT[skip:] + TEXT)
    while len(halves) / 2 / baud < seconds + 1:
        for code in codes:
            for bit in [0, *((code >> i) & 1 for i in range(5))]:
                halves += [bit, bit]
            halves += [1, 1, 1]
    count = round(seconds * RATE)
    index = (np.arange(count) / RATE * 2 * baud).astype(int)
    return fm((np.array(halves)[index] - 0.5) * shift_hz, RATE)


VARICODE = {
    " ": "1",
    "1": "10111101",
    "C": "10101101",
    "D": "10110101",
    "E": "1110111",
    "K": "101111101",
    "Q": "111011101",
    "S": "1101111",
    "T": "1101101",
}


def psk31(rng: np.random.Generator, seconds: float) -> IQ:
    """BPSK at 31.25 baud: a 0 reverses the phase, behind a cosine-shaped envelope. Starts with
    idle.
    """
    sps = round(RATE / 31.25)
    skip = int(rng.integers(0, len(TEXT)))
    text = TEXT[skip:] + TEXT * (1 + int(seconds))
    bits = "0" * 16 + "".join(VARICODE[letter] + "00" for letter in text)
    needed = int(seconds * 31.25) + 3
    flips = np.array([bit == "0" for bit in bits[:needed]])
    symbols = np.where(np.cumsum(flips) % 2, -1.0, 1.0)
    ramp = 0.5 - 0.5 * np.cos(np.pi * np.arange(sps) / sps)
    levels = symbols[:-1, None] * (1 - ramp) + symbols[1:, None] * ramp
    return unit(levels.ravel()[: round(seconds * RATE)].astype(np.complex64))


COSTAS = (3, 1, 4, 0, 6, 5, 2)
GRAY = np.array([0, 1, 3, 2, 5, 6, 4, 7])
FREE_TEXT = " 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ+-./?"
MESSAGE = "TEST1 TEST1"
PARITY = """
    8329ce11bf31eaf509f27fc0 761c264e25c2593354931320 dc265902fb277c6410a1bdc0
    1b3f417858cd2dd33ec7f620 09fda4fee04195fd034783a0 077cccc11b8873ed5c3d48a0
    29b62afe3ca036f4fe1a9da0 6054faf5f35d96d3b0c8c3e0 e20798e4310eed27884ae900
    775c9c08e80e26ddae563180 b0b811028c2bf997213487c0 18a0c9231fc60adf5c5ea320
    76471e8302a0721e01b12b80 ffbccb80ca8341fafb47b2e0 66a72a158f9325a2bf671700
    c4243689fe85b1c51363a180 0dff739414d1a1b34b1c2700 15b48830636c8b99894972e0
    29a89c0d3de81d665489b0e0 4f126f37fa51cbe61bd6b940 99c47239d0d97d3c84e09400
    1919b75119765621bb4f1e80 09db12d731faee0b86df6b80 488fc33df43fbdeea4eafb40
    827423ee40b675f756eb5fe0 abe197c484cb74757144a9a0 2b500e4bc0ec5a6d2bdbdd00
    c474aa53d702187616693600 8eba1a13db3390bd6718cec0 753844673a27782cc42012e0
    06ff83a145c37035a5c12680 3b37417858cc2dd33ec3f620 9a4a5a28ee17ca9c324842c0
    bc29f465309c977e89610a40 2663ae6ddf8b5ce2bb294880 46f231efe457034c18144180
    3fb2ce85abe9b0c72e06fbe0 de87481f282c153971a0a2e0 fcd7ccf23c69fa99bba14120
    f0261447e9490ca8e474cec0 4410115818196f95cdd70120 088fc31df4bfbde2a4eafb40
    b8fef1b6307729fb0a078c00 5afea7acccb77bbc9d99a900 49a7016ac653f65ecdc90760
    1944d085be4e7da8d6cc7d00 251f62adc4032f0ee7140020 56471f8702a0721e00b12b80
    2b8e4923f2dd51e2d537fa00 6b550a40a66f4755de95c260 a18ad28d4e27fe92a4f6c840
    10c2e586388cb82a3d807580 ef34a41817ee02133db2eb00 7e9c0c54325a9c15836e0000
    3693e572d1fde4cdf079e860 bfb2cec5abe1b0c72e07fbe0 7ee18230c583cccc57d4b080
    a066cb2fedafc9f526641260 bb23725abc47cc5f4cc4cd20 ded9dba3bee40c59b5609b40
    d9a7016ac653e6decdc90360 9ad46aed5f707f280ab5fc40 e5921c77822587316d7d3c20
    4f14da8242a8b86dca733520 8b8b507ad467d4441df770e0 22831c9cf1169467ad04b680
    213b838fe2ae54c38ee71800 5d926b6dd71f085181a4e120 66ab79d4b29ee6e69509e560
    958148682d748a38dd68baa0 b8ce020cf069c32a723ab140 f4331d6d461607e957527460
    6da23ba424b9596133cf9c80 a636bcbc7b30c5fbeae67fe0 5cb0d86a07df654a9089a200
    f11f106848780fc9ecdd80a0 1fbb5364fb8d2c9d730d5ba0 fcb86bc70a50c9d02a5d0340
    a534433029eac15f322e34c0 c989d9c7c3d3b8c55d751300 7bb38b2f0186d46643ae9620
    2644ebadeb44b9467d1f42c0 608cc857594bfbb55d696000
"""  # 83 rows of 91 bits, in hexadecimal


def ft8_symbols(message: str) -> NDArray[np.int64]:
    """Free text of 13 letters, CRC-14, LDPC(174,91), Gray code and three Costas arrays."""
    value = 0
    for letter in message.rjust(13):
        value = value * len(FREE_TEXT) + FREE_TEXT.index(letter)
    payload = np.concatenate([bits_of(value, 71), np.zeros(6, np.uint8)])  # n3 = 0, i3 = 0
    check = crc(np.concatenate([payload, np.zeros(5, np.uint8)]), 0x2757, 14)
    word = np.concatenate([payload, bits_of(check, 14)])
    rows = np.array([bits_of(int(row, 16) >> 5, 91) for row in PARITY.split()])
    parity = (rows.astype(int) @ word.astype(int)) % 2
    coded = np.concatenate([word, parity]).reshape(-1, 3)
    data = GRAY[coded[:, 0] * 4 + coded[:, 1] * 2 + coded[:, 2]]
    return np.concatenate([COSTAS, data[:29], COSTAS, data[29:], COSTAS])


def ft8(rng: np.random.Generator, seconds: float) -> IQ:
    """One 12.64 s transmission in each 15 s slot, half a second into it."""
    sps = round(0.16 * RATE)
    tones = ft8_symbols(MESSAGE).astype(float)
    tones = np.concatenate([tones[:1], tones, tones[-1:]])
    t = np.arange(-1.5 * sps, 1.5 * sps) / sps
    k = np.pi * np.sqrt(2 / np.log(2)) * 2.0  # bandwidth times symbol length is 2
    pulse = 0.5 * (special.erf(k * (t + 0.5)) - special.erf(k * (t - 0.5)))
    train = np.zeros(tones.size * sps)
    train[sps // 2 :: sps] = tones
    freq = signal.fftconvolve(train, pulse, mode="same")[sps:-sps] - 3.5
    burst = fm(freq * 6.25, RATE)
    ramp = 0.5 - 0.5 * np.cos(np.pi * np.arange(sps // 8) / (sps // 8))
    burst[: ramp.size] *= ramp
    burst[-ramp.size :] *= ramp[::-1]
    out = np.zeros(round(seconds * RATE), np.complex64)
    for start in range(round(0.5 * RATE), out.size, round(15 * RATE)):
        part = burst[: out.size - start]
        out[start : start + part.size] = part
    return out


SSTV_MODES = {  # VIS code and the tones of a line: (ms, Hz), or (ms, None) for a colour
    "martin-m1": (
        44,
        [(4.862, 1200), (0.572, 1500)] + [(146.432, None), (0.572, 1500)] * 3,
    ),
    "scottie-s1": (
        60,
        [(1.5, 1500), (138.24, None)] * 2 + [(9.0, 1200), (1.5, 1500), (138.24, None)],
    ),
}


def picture(rng: np.random.Generator, seconds: float, mode: str = "martin-m1") -> NDArray:
    """The tone frequency of an SSTV transmission: VIS header, then lines of a made-up picture."""
    code, line = SSTV_MODES[mode]
    seven = [(code >> i) & 1 for i in range(7)]
    tones: list[tuple[float, float]] = [(300, 1900), (10, 1200), (300, 1900), (30, 1200)]
    tones += [(30, 1100 if bit else 1300) for bit in [*seven, sum(seven) % 2]]
    tones.append((30, 1200))
    if mode.startswith("scottie"):
        tones.append((9.0, 1200))
    bars = rng.uniform(1500, 2300, (3, 8))
    length = sum(ms for ms, _ in line)
    for row in range(int(seconds * 1000 / length) + 1):
        colour = 0
        for ms, hz in line:
            if hz is not None:
                tones.append((ms, hz))
                continue
            level = np.repeat(bars[colour], 20) + 150 * np.sin(np.arange(160) / 9 + row / 7)
            level += rng.normal(0, 40, 160)
            tones += [(ms / 160, float(v)) for v in np.clip(level, 1500, 2300)]
            colour += 1
    times, values = np.array(tones).T
    ends = np.cumsum(times) / 1000
    at = np.arange(round(seconds * RATE)) / RATE
    return values[np.minimum(np.searchsorted(ends, at, side="right"), values.size - 1)]


def sstv(rng: np.random.Generator, seconds: float) -> IQ:
    """As sent by a single-sideband transmitter on the upper side."""
    return fm(picture(rng, seconds), RATE)


def sstv_lower(rng: np.random.Generator, seconds: float) -> IQ:
    return fm(-picture(rng, seconds, "scottie-s1"), RATE)


def sstv_on_fm(rng: np.random.Generator, seconds: float) -> IQ:
    """The same audio on a narrow FM transmitter with 3 kHz deviation."""
    audio = np.sin(2 * np.pi * np.cumsum(picture(rng, seconds)) / RATE)
    return fm(3000 * signal.resample_poly(audio, 4, 1), 4 * RATE)


def rtty(rng: np.random.Generator, seconds: float) -> IQ:
    return teletype(rng, seconds)


def rtty_wide(rng: np.random.Generator, seconds: float) -> IQ:
    return teletype(rng, seconds, 50.0, 450.0)


MARKERS = (TEXT.strip(), "TEST1")
HF = (28_000_000, 29_000_000)

GENERATORS = (
    Generator("cw", RATE, 100.0, (28_000_000, 28_070_000), cw, 5.0, MARKERS),
    Generator("rtty", RATE, 250.0, (28_080_000, 28_100_000), rtty, 4.0, MARKERS),
    Generator("psk31", RATE, 50.0, (28_120_000, 28_150_000), psk31, 4.0, MARKERS),
    Generator("ft8", RATE, 50.0, (28_074_000, 28_077_000), ft8, 8.0, (MESSAGE, "TEST1")),
    Generator("sstv", RATE, 1250.0, (28_670_000, 28_690_000), sstv, 4.0, offset_hz=1700.0),
)

# Other forms of the same types, for the tests.
RTTY_WIDE = Generator("rtty", RATE, 600.0, HF, rtty_wide, 4.0, MARKERS)
SSTV_LOWER = Generator("sstv", RATE, 1250.0, HF, sstv_lower, 4.0, offset_hz=-1700.0)
SSTV_ON_FM = Generator("sstv", 4 * RATE, 10_000.0, (144_500_000, 145_800_000), sstv_on_fm, 4.0)


def repeater_ident(rng: np.random.Generator, seconds: float) -> IQ:
    """FM with a keyed audio tone, without any interruption of the carrier."""
    envelope = abs(keyed(rng, seconds, 25))
    return fm(900 * envelope * np.sin(2 * np.pi * 850 * np.arange(len(envelope)) / RATE), RATE)


def colour_test(code: int) -> IQ:
    """Flat grey Robot 36 or PD90 raster with a VIS leader and exact line sync."""
    bits = [(code >> i) & 1 for i in range(7)]
    tones = [(300, 1900), (10, 1200), (300, 1900), (30, 1200)]
    tones.extend((30, 1100 if bit else 1300) for bit in [*bits, sum(bits) % 2])
    tones.append((30, 1200))
    if code == 8:
        for row in range(240):
            tones.extend(
                [
                    (9, 1200),
                    (3, 1500),
                    (88, 1900),
                    (4.5, 2300 if row % 2 else 1500),
                    (1.5, 1900),
                    (44, 1900),
                ]
            )
    elif code == 99:
        tones.extend([(20, 1200), (2.08, 1500), (680.96, 1900)] * 128)
    else:
        raise ValueError("expected Robot 36 or PD90")
    tones.append((100, 1500))
    lengths, frequencies = np.array(tones).T
    counts = np.diff(np.rint(np.cumsum(np.r_[0, lengths]) * 12).astype(int))
    return fm(np.repeat(frequencies, counts), RATE)


def feldhell() -> IQ:
    """A strip of repeating test columns at two samples per dot before interpolation."""
    columns = np.array(
        [
            [0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0],
            [0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1, 0, 0],
            [0] * 14,
        ]
    )
    return np.repeat(np.tile(columns.ravel(), 30), 48).astype("c8")


def television() -> IQ:
    """Negative AM test bars with 625-line field timing at 8 MHz."""
    x = np.full(320000, 0.7, "f4")
    for start in (0, 160000):
        for j in range(5):
            x[start + j * 256 : start + j * 256 + 218] = 1
        for j in range(305):
            at = start + 2560 + 512 * j
            x[at : at + 38] = 1
            x[at + 84 : at + 500] = np.repeat([0.15, 0.7, 0.3, 0.55], 104)
    return x.astype("c8")


def datv_tables():
    # FFmpeg testsrc2, one MPEG-2 stream. Preserve both independent CRCs.
    pat = bytes.fromhex("474000120000b00d0001c100000001f0002ab104b2").ljust(188, b"\xff")
    pmt = bytes.fromhex("475000120002b0120001c10000e100f00002e100f0009e8b23d1").ljust(188, b"\xff")
    return pat, pmt


def filtered_noise(seed: int, seconds: int):
    """A narrow 1100 Hz low-pass interferer with no modulation or text."""
    x = np.random.default_rng(seed).standard_normal(96000 * seconds, dtype="f4").view("c8")
    return signal.sosfilt(signal.butter(6, 1100, fs=48000, output="sos"), x).astype("c8")
