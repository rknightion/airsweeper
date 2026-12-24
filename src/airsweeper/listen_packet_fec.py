"""Private packet radio export requires both error correction and the inner AX.25 FCS."""

from airsweeper.detectors import hdlc, packet
from airsweeper.listen_packet import blocks, distinct

NAME = "packet-fec"
VERSION = 2
MODES = ("il2p", "fx25")


def _paths(hz, rate):
    if hz.size >= rate * 0.06:
        for bits, speed in packet._audio(hz, rate):
            yield bits, speed, False
    for speed in (4800, 9600, 1200, 2400):
        step = rate / speed
        if step < 2 or hz.size < 144 * step:
            continue
        values = hdlc.direct(hz, step)
        for bits in hdlc.slices(values, [(0, hz.size)], step):
            yield bits, speed, True
        if speed == 1200:
            for bits in hdlc.afsk(hz, rate, speed, [(0, hz.size)]):
                yield bits, speed, False


def read(iq, rate, mode):
    if mode not in MODES:
        raise ValueError("expected il2p or fx25")
    hits = []
    for left, start, hz in blocks(iq, rate):
        if mode == "il2p":
            for when, raw in packet.four_level_frames(hz, rate):
                sample = left + round(when * rate)
                if start <= sample < start + 4 * rate:
                    hits.append((sample, 9600, raw))
        for bits, speed, direct in _paths(hz, rate):
            for kind, at, raw in packet.frames(bits, direct):
                if kind != mode:
                    continue
                sample = left + round(at * rate / speed)
                if start <= sample < start + 4 * rate:
                    hits.append((sample, speed, raw))
    for delay, decoded in distinct(hits, rate):
        yield delay, "RS and AX.25 FCS", decoded
