"""An offline helper edit makes both hit and no-hit intervals eligible for replay."""

import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest

from airsweeper.cli import main
from airsweeper.harvest.decode import build
from airsweeper.synth import amateur, pulses, srd
from airsweeper.synth.scene import mix, write_scene

HZ = 144_144_000


def _recordings(folder, reader):
    rng = np.random.default_rng(7)
    match reader:
        case "listen-psk31":
            wave, rate, width = amateur.psk31(rng, 5), 12000, 6500
        case "packet-repeated-ppm":
            wave, rate = pulses.ppm(rng, 36, 3)
            width = 90000
        case "packet-fsk-30000":
            wave, rate = pulses.fsk(rng, 25)
            width = 90000
        case "packet-fsk-2504":
            wave, rate, width = srd.pattern(rng), 500000, 180000
        case _:
            raise ValueError(reader)
    lead = rate // 20 if reader.startswith("packet-") else 0
    noise = mix([], HZ, rate, max(0.8, (lead + len(wave)) / rate), rng, noise_rms=0.001)
    hit = noise.copy()
    hit[lead : lead + len(wave)] += 0.4 * wave
    write_scene(folder, "hit", hit, HZ, rate)
    write_scene(folder, "quiet", noise, HZ, rate)
    return width


@pytest.mark.parametrize(
    ("reader", "dependency"),
    [
        pytest.param("listen-psk31", "detectors/amateur.py", id="psk31-detector"),
        pytest.param("listen-psk31", "varicode.py", id="psk31-alphabet"),
        pytest.param("packet-repeated-ppm", "listen_pulses.py", id="pulse-reader"),
        pytest.param("packet-repeated-ppm", "detectors/burst_formats.py", id="ppm-helper"),
        pytest.param("packet-fsk-30000", "detectors/burst_formats.py", id="fsk-helper"),
        pytest.param("packet-fsk-2504", "detectors/srd.py", id="pattern-helper"),
    ],
)
def test_helper_edits_make_completed_cuts_outstanding(
    tmp_path, capsys, monkeypatch, reader, dependency
):
    width = _recordings(tmp_path, reader)
    assert (
        main(
            [
                "harvest",
                "--data",
                str(tmp_path),
                "--jobs",
                "1",
                "--retain",
                "--channel",
                f"{HZ}:{width}:observe",
                str(tmp_path),
            ]
        )
        == 0
    )
    replay = [
        "backfill",
        "--data",
        str(tmp_path),
        "--kind",
        "signal",
        "--reader",
        reader,
        "--read-from",
        "original",
    ]
    assert main([*replay, "--apply"]) == 0
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        assert db.execute(
            "select path,state from interval_work where decoder=? order by path", (reader,)
        ).fetchall() == [
            (str(tmp_path / "hit.sigmf-meta"), "found"),
            (str(tmp_path / "quiet.sigmf-meta"), "empty"),
        ]
    capsys.readouterr()
    assert main(replay) == 0
    assert "0 outstanding cuts" in capsys.readouterr().out

    other_family = "packet-repeated-ppm" if reader == "listen-psk31" else "listen-psk31"
    controls = ["observe", "listen-ft8", "packet-pocsag", other_family]
    if dependency == "detectors/burst_formats.py":
        controls.append("packet-fsk-2504")
    elif dependency == "detectors/srd.py":
        controls.append("packet-fsk-30000")
    unchanged = {name: build(name) for name in controls}
    read_bytes = Path.read_bytes
    source_path = Path(__file__).resolve().parents[1] / "src" / "airsweeper" / dependency

    def edited(path):
        data = read_bytes(path)
        return data + b"\n# simulated source edit\n" if path == source_path else data

    build.cache_clear()
    try:
        with monkeypatch.context() as patched:
            patched.setattr(Path, "read_bytes", edited)
            assert main(replay) == 0
            assert "2 outstanding cuts" in capsys.readouterr().out, (
                "dependency edit did not invalidate found and empty cuts"
            )
            assert {name: build(name) for name in controls} == unchanged
    finally:
        build.cache_clear()
