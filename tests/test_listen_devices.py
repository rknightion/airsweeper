"""Generated channels through the private database option and offline channel bank."""

import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest
from scipy import signal

from airsweeper import cli
from airsweeper.listen_devices import DEVICES, packets
from airsweeper.synth import lora, srd, telemetry
from airsweeper.synth.scene import write_scene


def generated(mode):
    if mode == "enocean":
        return np.pad(srd.erp1(), 6000), 500000
    if mode == "knx-rf":
        return np.pad(srd.knx(), 6000), 16 * 32768
    if mode == "lorawan":
        return np.pad(lora.packet([0, *range(22)], 7, 250000, 52), 5000), 500000
    if mode == "sigfox":
        x = signal.resample_poly(srd.sigfox_wave(np.random.default_rng(7), 3, 100, (4,)), 125, 2)
        phase = np.exp(2j * np.pi * 30000 * np.arange(len(x)) / 250000)
        return 0.35 * x * (phase + phase.conj()), 250000
    if mode == "lora":
        return np.pad(lora.packet(list(range(20)), 9, 250000, 43), 5000), 500000
    if mode == "wize-ld1200":
        return np.pad(telemetry.wize(np.random.default_rng(7)), (6000, 6000)), 48000
    gen = (
        srd.zigbee(checked=True)
        if mode == "zigbee-subghz"
        else next(g for g in srd.GENERATORS if g.type == mode)
    )
    return gen.make(np.random.default_rng(7), 1.0), int(gen.rate_hz)


@pytest.mark.parametrize(
    "mode",
    [
        "sigfox",
        "e9ca",
        "lora",
        "lorawan",
        "enocean",
        "knx-rf",
        "telemetry-crc8",
        "mbus-n-b",
        "ramses2",
        "mbus-2400",
        "wmbus",
        "wize-ld1200",
        "zigbee-subghz",
        "fhss-23000",
        "cc-76800",
        "si443x",
        "paired-fsk",
        "paired-2400",
        "v23-kermit",
        "zwave",
    ],
)
def test_command(tmp_path, mode):
    iq, rate = generated(mode)
    write_scene(tmp_path / "recordings", "test", np.asarray(iq, dtype="c8"), 440000000, rate)
    db = tmp_path / "store.db"
    args = [
        "listen",
        "440",
        "--mode",
        mode,
        "--data",
        str(tmp_path),
        "--out",
        str(tmp_path / "out"),
        "--database",
        str(db),
    ]
    assert cli.main(args) == 1
    assert not db.exists()
    counts = []
    for _ in range(2):
        assert cli.main([*args, "--save-data"]) == 0
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute(
                "SELECT protocol,passed,check_kind,sample_offset,fields FROM messages"
            ).fetchall()
            assert rows
            if mode == "sigfox":
                assert len(rows) == 2
                assert {json.loads(row[-1])["event_index"] for row in rows} == {-30000, 30000}
            for protocol, passed, check, sample, fields in rows:
                assert protocol == mode and passed == 1 and check and 0 <= sample < len(iq)
                assert json.loads(fields)["decoder"].startswith("listen_")
                if mode in ("enocean", "knx-rf"):
                    assert json.loads(fields)["decoded"]["parties"][0]["role"] == "sender"
                if mode == "lorawan":
                    data = json.loads(fields)["decoded"]
                    assert data["message_type"] == "join-request"
                    assert data["device_eui"] == "0f0e0d0c0b0a0908"
                if mode == "lora":
                    data = json.loads(fields)["decoded"]
                    assert check == "LoRa PHY CRC-16"
                    assert data["network"] == "meshtastic"
                    assert data["packet_id"] == 0x0B0A0908
                    assert "body_hex" not in data
            counts.append(len(rows))
    assert counts[0] == counts[1]


def test_voice_slice_cannot_mask_wide_packet(tmp_path):
    iq, rate = generated("lora")
    recordings = tmp_path / "recordings"
    write_scene(recordings, "voice", np.zeros(48000, dtype="c8"), 440000000, 48000)
    # Offset the packet by 50 kHz to exercise the wider bank's oscillator.
    z = iq * np.exp(2j * np.pi * 50000 * np.arange(len(iq)) / rate)
    write_scene(recordings, "wide", z.astype("c8"), 439950000, rate)
    db = tmp_path / "output.db"
    assert (
        cli.main(
            [
                "listen",
                "440",
                "--mode",
                "lora",
                "--data",
                str(tmp_path),
                "--out",
                str(tmp_path / "out"),
                "--database",
                str(db),
                "--save-data",
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM messages WHERE protocol='lora'").fetchone() == (
            1,
        )


def test_repeated_frames_in_one_burst(tmp_path):
    from datetime import datetime

    rate = 240000
    frame = srd.e9ca(np.random.default_rng(11))
    iq = np.pad(np.tile(frame, 2), 12000)
    write_scene(tmp_path / "recordings", "test", iq.astype("c8"), 440000000, rate)
    db = tmp_path / "store.db"
    args = [
        "listen",
        "440",
        "--mode",
        "e9ca",
        "--data",
        str(tmp_path),
        "--out",
        str(tmp_path / "out"),
        "--database",
        str(db),
        "--save-data",
    ]
    assert cli.main(args) == 0
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute(
            "SELECT sample_offset,utc,fields FROM messages ORDER BY sample_offset"
        ).fetchall()
    assert len(rows) == 2
    a, b = rows
    assert json.loads(a[2])["decoded"] == json.loads(b[2])["decoded"]
    assert abs(b[0] - a[0] - len(frame)) < 48
    elapsed = (datetime.fromisoformat(b[1]) - datetime.fromisoformat(a[1])).total_seconds()
    assert elapsed == pytest.approx(len(frame) / rate, abs=0.0002)


@pytest.mark.parametrize("mode", ["cc-50000", "repeated-ppm", "fsk-30000", "fsk-2504"])
def test_coherent_and_observations(tmp_path, mode):
    from airsweeper.synth import cc50, pulses

    rng = np.random.default_rng(7)
    if mode == "cc-50000":
        g = cc50.GENERATORS[0]
        iq, rate = g.make(rng, 1.0), int(g.rate_hz)
    elif mode == "repeated-ppm":
        iq, rate = pulses.ppm(rng, 36, 3)
    elif mode == "fsk-30000":
        iq, rate = pulses.fsk(rng, 25)
    else:
        iq, rate = generated(mode)
    write_scene(tmp_path / "recordings", "test", iq.astype("c8"), 440000000, rate)
    db = tmp_path / "store.db"
    args = [
        "listen",
        "440",
        "--mode",
        mode,
        "--data",
        str(tmp_path),
        "--out",
        str(tmp_path / "out"),
        "--database",
        str(db),
        "--save-data",
    ]
    for _ in range(2):
        assert cli.main(args) == 0
        with closing(sqlite3.connect(db)) as conn:
            checked = conn.execute(
                "SELECT count(*) FROM messages WHERE protocol=? AND passed=1", (mode,)
            ).fetchone()[0]
            observed = conn.execute(
                "SELECT count(*) FROM observations WHERE protocol=?", (mode,)
            ).fetchone()[0]
            if mode == "cc-50000":
                assert checked > 0 and observed == 0
            else:
                assert checked == 0 and observed > 0
                assert conn.execute("SELECT count(*) FROM messages").fetchone() == (0,)


@pytest.mark.parametrize("continuous", [True, False])
def test_packets_after_survey_limit(continuous):
    rate = 240000
    frame = srd.e9ca(np.random.default_rng(11))
    iq = np.zeros(2 * rate, "c8")
    if continuous:
        iq[:] = 1
    iq[rate // 20 : int(1.6 * rate)] = 1
    for start in [0.6, 0.99, 1.35]:
        at = round(start * rate)
        iq[at : at + len(frame)] = frame
    times = [t for t, *_ in packets(iq, rate, "e9ca")]
    assert times == pytest.approx([0.6, 0.99, 1.35], abs=0.0003)


@pytest.mark.parametrize("mode", ["sensor-rtl433", "flex"])
@pytest.mark.parametrize("timeout", [True, False])
def test_external_retry(tmp_path, monkeypatch, mode, timeout):
    import subprocess

    from airsweeper.synth import paging

    attempts = []

    def external(cmd, **kwargs):
        attempts.append(cmd[0])
        if len(attempts) == 1:
            if timeout:
                raise subprocess.TimeoutExpired(cmd, 1)
            raise subprocess.CalledProcessError(2, cmd)
        return subprocess.CompletedProcess(cmd, 0, b"")

    monkeypatch.setattr(subprocess, "run", external)
    if mode == "flex":
        iq, rate = paging.make_flex(np.random.default_rng(1), 6), 48000
    else:
        iq, rate = np.ones(100000, "c8"), 1000000
    for i in range(2):
        write_scene(
            tmp_path / "recordings",
            f"sample{i}",
            iq,
            440000000,
            rate,
            start=f"2026-01-01T00:0{i}:00Z",
        )
    db = tmp_path / "store.db"
    args = [
        "listen",
        "440",
        "--mode",
        mode,
        "--data",
        str(tmp_path),
        "--out",
        str(tmp_path / "out"),
        "--database",
        str(db),
        "--save-data",
    ]
    for result, expected in [(1, 1), (0, 0)]:
        assert cli.main(args) == result
        with closing(sqlite3.connect(db)) as conn:
            states = [
                json.loads(row[0])["retry"] for row in conn.execute("select batch from progress")
            ]
            assert len(states) == 2 and sum(map(bool, states)) == expected
    before = len(attempts)
    assert before >= 3
    assert cli.main(args) == 0 and len(attempts) == before


@pytest.mark.parametrize("shift", [0, 1, 7])
def test_wmbus_clock_after_channel_bank(tmp_path, shift):
    from airsweeper.listen import bank, recordings
    from airsweeper.storage import Folder

    iq, rate = generated("wmbus")
    folder = Folder(tmp_path)
    hz = 440000000
    write_scene(folder.recordings, "test", np.pad(iq, (shift, 0)), hz, rate)
    [(cut, channels)] = recordings.find(folder, [], [hz], None, None)
    x = np.concatenate([part[0] for part in bank.channels(cut, channels, 1, 500000)])
    rows = list(packets(x, 500000, "wmbus"))
    assert [r[0] for r in rows] == pytest.approx([0.05, 0.3957, 0.7178], abs=0.001)
    assert all(check == "EN 13757 CRC-16" and data["complete"] for _, check, data, *_ in rows)


@pytest.mark.parametrize("variant", ["T", "C", "S"])
@pytest.mark.parametrize("clock", [495000, 500000, 505000])
def test_wmbus_repeats_with_clock_error(variant, clock):
    from airsweeper.synth.scene import resample

    baud, sps = (32768, 24) if variant == "S" else (100000, 8)
    frame = srd.mbus_burst(np.random.default_rng(7), (variant,), sps, baud)
    iq = resample(frame, baud * sps, clock)
    rows = list(packets(np.pad(np.tile(iq, 2), 3000), 500000, "wmbus"))
    first, second = rows
    assert second[0] - first[0] == pytest.approx(len(iq) / 500000, abs=2 / baud)
    assert all(row[2]["variant"] == variant and row[2]["complete"] for row in rows)


def window_probe(mode):
    from airsweeper.synth import cc50, pulses, sensors

    rng = np.random.default_rng(7)
    if mode == "beacon-406":
        from airsweeper.synth.satellite import beacon

        return beacon(rng, 2), 24000
    if mode == "beacon-406-sgb":
        from tests.test_listen_sgb import RATE, waveform, word

        return np.pad(waveform(word()), RATE // 4), RATE
    if mode == "beacon-homing":
        t = np.arange(96000) / 48000
        hz = 1550 - (t * 3 % 1) * 1200
        return 1 + 0.8 * np.cos(2 * np.pi * np.cumsum(hz) / 48000), 48000
    if mode == "cc-50000":
        g = cc50.GENERATORS[0]
        return g.make(rng, 1.0), int(g.rate_hz)
    if mode == "repeated-ppm":
        return pulses.ppm(rng, 36, 3)
    if mode == "fsk-30000":
        return pulses.fsk(rng, 25)
    if mode == "tyre-rtl433":
        return generated("toyota-tpms")
    if mode == "sensor-rtl433":
        return np.pad(sensors.weather(rng), 10000), sensors.RATE
    if mode == "eurochron":
        # Repetition alone cannot certify data. This is an unrelated OOK train.
        return pulses.ppm(rng, 36, 3)
    if mode == "meshcore":
        return np.pad(lora.packet(list(range(20)), 8, 62500, 18), 5000), 125000
    return generated("lora" if mode == "meshtastic" else mode)


@pytest.mark.parametrize(
    "mode", sorted(m for m, (family, _) in DEVICES.items() if family in {"space", "sondes"})
)
def test_external_reader_gets_one_contiguous_cut(mode, monkeypatch):
    from importlib import import_module

    family, rate = DEVICES[mode]
    reader = import_module("airsweeper.listen_" + family)
    seen = []

    def read(iq, fs, requested, **kwargs):
        seen.append((len(iq), fs, requested))
        yield 1.25, "generated", {"type": mode}

    monkeypatch.setattr(reader, "read", read)
    for pad in (0, 7, rate // 3):
        x = np.zeros(2 * rate + pad, "c8")
        assert list(packets(x, rate, mode)) == [
            (1.25, "generated", {"type": mode}, reader.NAME, reader.VERSION)
        ]
        assert seen.pop() == (len(x), rate, mode)
        assert not seen


# External decoders and amateur modems own the framing state for a whole cut.
@pytest.mark.parametrize(
    "mode",
    sorted(m for m, (family, _) in DEVICES.items() if family not in {"amateur", "space", "sondes"}),
)
def test_packet_windows(mode):
    """Same checked identities, including repeats, after moving the file boundary."""
    import shutil
    from collections import Counter

    from scipy.signal import resample_poly

    if mode in {
        "eurochron",
        "sensor-rtl433",
        "toyota-tpms",
        "tyre-rtl433",
        "x3d",
    } and not shutil.which("rtl_433"):
        pytest.skip("requires rtl_433")
    samples, rate = window_probe(mode)
    target = DEVICES[mode][1]
    iq = resample_poly(np.asarray(samples, "c8"), target, rate)
    # A small background makes the burst boundaries independent of exact zeros.
    if mode in {"toyota-tpms", "x3d", "sensor-rtl433"}:
        rng = np.random.default_rng(19)
        iq += 0.001 * (rng.normal(size=len(iq)) + 1j * rng.normal(size=len(iq)))

    def checked(y):
        result = Counter()
        for _, check, d, *_ in packets(y, target, mode):
            if not check:
                assert d["certainty"] == "measured"
                result[("measured", d.get("modulation"))] += 1
                continue
            identity = d.get("frame_hex") or json.dumps(
                {
                    k: v
                    for k, v in d.items()
                    if k not in ("symbol_rate", "offset_hz", "snr_db", "level_db")
                },
                sort_keys=True,
            )
            result[check, identity] += 1
        return result

    expected = checked(iq)
    if mode == "eurochron":
        assert not expected
    else:
        assert expected
    third = len(iq) // 3
    for lead, tail in [(third, 0), (0, third), (7, 1)]:
        assert checked(np.pad(iq, (lead, tail))) == expected


def test_weak_transmissions_beside_a_louder_key_up():
    from scipy.signal import resample_poly

    rate = DEVICES["e9ca"][1]
    rng = np.random.default_rng(342)
    frame = resample_poly(srd.e9ca(rng), rate, 240000)
    iq = (0.001 * (rng.normal(size=rate) + 1j * rng.normal(size=rate))).astype("c8")
    for start in [rate // 5, rate * 4 // 5]:
        iq[start : start + len(frame)] += frame * 0.05
    iq[rate // 2 : rate // 2 + rate // 20] += 1
    for shift in [0, rate // 3, 7]:
        rows = list(packets(np.pad(iq, (shift, 0)), rate, "e9ca"))
        assert [t - shift / rate for t, *_ in rows] == pytest.approx([0.2, 0.8], abs=0.001)
        assert rows[0][2]["frame_hex"] == rows[1][2]["frame_hex"]
