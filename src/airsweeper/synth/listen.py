"""Invented voice test inputs. No recorded speech, identities or locations."""

from __future__ import annotations

import numpy as np

from airsweeper.synth import fourfsk as f
from airsweeper.synth import hdlc
from airsweeper.synth.base import IQ, crc, random_bits, rrc_taps


def x2(rng: np.random.Generator, seconds: float) -> IQ:
    """X2-TDMA base voice sync on a 30 ms slot grid. Random payload."""
    slots = random_bits(rng, (int(seconds / 0.03) + 1) * 288).reshape(-1, 288)
    slots[:, 120:168:2] = [int(c) for c in "001010111110101110001100"]
    slots[:, 121:168:2] = 1
    return f.dmr_iq(slots.ravel())[: round(seconds * f.RATE)]


def test_pcm() -> bytes:
    """A changing test signal for an 8 kHz codec, from synthetic FM."""
    iq = f.make_dmr_base(np.random.default_rng(3), 3)
    return (np.angle(iq[1::6] * iq[::6].conj()) * 26000).astype("<i2").tobytes()


def m17_audio(payload: bytes) -> IQ:
    """Two 3200 bit/s Codec2 blocks per RF frame."""
    bits = f.m17_bits(np.random.default_rng(5), len(payload) // 16, payload)
    return f.one_over(
        f.four_level(bits, 10, f.RATE, 800, rrc_taps(10, 0.5, 12)), len(payload) // 16 * 0.04 + 0.3
    )


def _check(data: bytes, poly: int, width: int, init: int = 0) -> int:
    return crc(np.unpackbits(np.frombuffer(data, np.uint8)), poly, width, init)


def reports() -> dict[str, tuple[str, str]]:
    """Valid and damaged decoder dumps. All test coordinates are zero."""

    def dump(data: bytes) -> str:
        return "".join(f"[{x:02X}]" for x in data)

    lsf = bytes(12) + bytes.fromhex("00250080") + bytes(12)
    lsf += _check(lsf, 0x5935, 16, 0xFFFF).to_bytes(2)
    dprs = b"TEST1>APRS:!0000.00N/00000.00E-"
    dstar = (
        f"DATA: $$CRC{int.from_bytes(hdlc.fcs(dprs + bytes([13])), 'little'):04X}," + dprs.decode()
    )
    packet = bytes.fromhex("000000001100000d0b230166") + bytes(8)
    reordered = np.frombuffer(packet, ">u2").byteswap().tobytes()
    packet += _check(reordered, 0x04C11DB7, 32).to_bytes(4, "little")
    dmr = (
        "Multi Block PDU Message\n  "
        + packet[:12].hex().upper()
        + "\n  "
        + packet[12:].hex().upper()
    )
    gps = bytes.fromhex("0022620000") + b"000PP0" + bytes([118, 88, 28, 3])
    gps += bytes([sum(gps) % 256]) + bytes(4)
    pn = bytes.fromhex("93d751219c2f6cd0ef0ff83df1732094ed1e7cd8")
    raw = bytes(a ^ b for a, b in zip(gps, pn, strict=True))
    gps += (_check(raw, 0x1021, 16) ^ 0xFFFF).to_bytes(2)
    return {
        "ysf": ("DCH1: " + dump(gps), "DCH1: " + dump(gps[:-1] + bytes([gps[-1] ^ 1]))),
        "m17": ("LSF: " + dump(lsf), "LSF: " + dump(lsf[:-1] + bytes([lsf[-1] ^ 1]))),
        "dstar": (dstar, dstar.replace("N/", "S/")),
        "dmr": (dmr, dmr[:-1] + ("1" if dmr[-1] == "0" else "0")),
    }
