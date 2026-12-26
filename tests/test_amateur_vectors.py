"""Independent PSK31 and FT8 vectors, with no received material."""

import numpy as np
import pytest

from airsweeper import listen_amateur
from airsweeper.detectors.amateur import Psk31
from airsweeper.synth import amateur

# Printable ASCII in order, from Table 1 of the ARRL article "PSK31: A New Radio-Teletype Mode".
_PRINTABLE_CODES = """
1 111111111 101011111 111110101 111011011 1011010101 1010111011 101111111
11111011 11110111 101101111 111011111 1110101 110101 1010111 110101111
10110111 10111101 11101101 11111111 101110111 101011011 101101011 110101101
110101011 110110111 11110101 110111101 111101101 1010101 111010111 1010101111
1010111101 1111101 11101011 10101101 10110101 1110111 11011011 11111101
101010101 1111111 111111101 101111101 11010111 10111011 11011101 10101011
11010101 111011101 10101111 1101111 1101101 101010111 110110101 101011101
101110101 101111011 1010101101 111110111 111101111 111111011 1010111111 101101101
1011011111 1011 1011111 101111 101101 11 111101 1011011
101011 1101 111101011 10111111 11011 111011 1111 111
111111 110111111 10101 10111 101 110111 1111011 1101011
11011111 1011101 111010101 1010110111 110111011 1010110101 1011010111
"""


def test_listen_psk31_distinguishes_p_from_capital_i(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(amateur, "TEXT", "pI ")
    # Use published codes on the sending side, not the production table under test.
    monkeypatch.setattr(amateur, "VARICODE", {"p": "111111", "I": "1111111", " ": "1"})
    iq = amateur.psk31(np.random.default_rng(1), 4.0)
    text = [data["text"] for _, _, data in listen_amateur.read(iq, 12000, "psk31")]
    assert text and "pI pI" in text[0], "published PSK31 code 111111 must decode to 'p'"


def test_psk31_decodes_every_printable_ascii_character() -> None:
    # An 'e' at each end keeps the test space away from the decoder's trimming.
    bits = "00".join(("11", *_PRINTABLE_CODES.split(), "11"))
    flips = np.fromiter((bit == "0" for bit in bits), dtype=np.bool_)
    assert Psk31._text(flips) == "e" + "".join(map(chr, range(32, 127))) + "e"


def test_psk31_codes_are_unique() -> None:
    codes = amateur.VARICODE.values()
    assert len(set(codes)) == len(amateur.VARICODE)


def test_ft8_symbols_match_wsjtx() -> None:
    # WSJT-X 3.0.0-rc1 ft8code 'SAMPLE /+9?' (free text), Channel symbols (79 tones).
    tones = "3140652 00004750732060671455670301641 3140652 02442216634335222415276566070 3140652"
    assert "".join(map(str, amateur.ft8_symbols("SAMPLE /+9?"))) == tones.replace(" ", "")
