"""Offline signalling checks using generated extractor output."""

import json

import numpy as np

from airsweeper import listen_itl, listen_space


def burst(bits):
    return f"RWA: i-100-t1 500 1626104167 A:OK I:1 100% 1.0 444 [{bits}]\n".encode()


def test_itl_access_header_and_sequence_gate(monkeypatch):
    rng = np.random.default_rng(37)
    bits = f"{0x3030F3:024b}11" + "0" * 94 + "".join(map(str, rng.integers(2, size=768)))
    frame = burst(bits)
    valid = {
        "type": "IridiumSTLMessage",
        "timestamp": 500,
        "msg": [2, 3, 4],
        "mt": "M01",
        "sat": "S01",
        "plane": 1,
        "itl_version": 2,
        "fixederrs": 0,
        "uplink": 0,
        "symbols": 444,
        "other": "absent",
    }

    def run(args, work, data=None):
        if args[0] == "iridium-extractor":
            assert "--offline" in args
            return frame
        assert data == frame and "-p" in args and "-e" in args and "IridiumSTLMessage" in args
        return b"\n".join(
            json.dumps(valid | change).encode()
            for change in [
                {},
                {"fixederrs": 1},
                {"msg": [2, 3, "unknown"]},
                {"uplink": 1},
                {"symbols": 443},
                {"itl_version": 0},
                {"type": "IridiumMSMessage"},
            ]
        )

    monkeypatch.setattr(listen_space, "_run", run)
    (packet,) = listen_space.read(np.zeros(1603, "c8"), 160000, "iridium", centre=listen_itl.CENTRE)
    delay, check, fields = packet
    assert delay == 0.5 and check == "ITL access, header and PRS" and fields["variant"] == "ITL"
    assert "other" not in fields
    for index in [0, 23, 24, 119]:
        damaged = bits[:index] + str(1 - int(bits[index])) + bits[index + 1 :]
        assert not list(listen_itl.candidates(burst(damaged)))
    assert not list(listen_itl.candidates(burst(bits[:-1])))
    assert not list(listen_itl.candidates(burst("0" * 888)))
    swapped = "".join(b + a for a, b in zip(bits[::2], bits[1::2], strict=True))
    assert len(list(listen_itl.candidates(burst(swapped).replace(b"RWA:", b"RAW:")))) == 1


def toolkit_check(parser, work):
    """Optional bench with the external toolkit and its own public PRS tables."""
    import sys

    sys.path.insert(0, str(parser.parent))
    import importlib

    itl = importlib.import_module("itl")

    i = f"{int(itl.PRS_HDR[2] + itl.PRS_PLANES[0], 16):0384b}"
    words = (itl.PRS_LIST[k * 128 + v] for v, k in enumerate([2, 3, 0, 1]))
    q = f"{int(''.join(words), 16):0384b}"
    previous = 0
    bits = f"{0x3030F3:024b}11" + "0" * 94
    for a, b in zip(i, q, strict=True):
        symbol = ["00", "10", "11", "01"].index(a + b)
        bits += ["00", "01", "11", "10"][(symbol - previous) % 4]
        previous = symbol

    def count(data):
        return len(list(listen_itl.frames(burst(data), str(parser), work, listen_space._run)))

    assert count(bits) == 1
    for j in (2, 32, 181, 821):
        assert count(bits[:j] + str(1 - int(bits[j])) + bits[j + 1 :]) == 0


if __name__ == "__main__":
    import sys
    from pathlib import Path
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as folder:
        toolkit_check(Path(sys.argv[1]).resolve(), Path(folder))
