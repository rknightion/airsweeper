import numpy as np
import pytest

from airsweeper import listen_mesh
from airsweeper.synth.lora import packet


@pytest.mark.parametrize(
    ("sf", "bw", "sync", "mode"),
    [(5, 125000, 18, "lora"), (8, 62500, 18, "meshcore"), (9, 250000, 43, "meshtastic")],
)
def test_mesh(sf, bw, sync, mode):
    iq = np.pad(packet(list(range(20)), sf, bw, sync), (5000, 5000))
    rng = np.random.default_rng(2)
    noise = 0.001 * (rng.normal(size=len(iq)) + 1j * rng.normal(size=len(iq)))

    def run(x):
        return list(listen_mesh.read(x, 2 * bw, mode))

    rows = run(iq + noise)
    assert len(rows) == 1
    _, _, data = rows[0]
    assert data["payload_bytes"] == 20 and data["factor"] == sf and data["coding_rate"] == "4/5"
    assert not data["payload_checked"]
    assert not run(noise)
    assert not run(iq * np.exp(2j * np.pi * 0.45 * np.arange(len(iq))) + noise)
