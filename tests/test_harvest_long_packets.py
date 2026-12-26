"""Generated LoRa and Sigfox frames through the harvest bank and saved cuts."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta

import numpy as np
import pytest
from scipy.signal import resample_poly

from airsweeper import listen_devices
from airsweeper.cli import main
from airsweeper.harvest import decode, parse, slices, store
from airsweeper.harvest.stream import windows
from airsweeper.synth import lora, srd
from airsweeper.synth.scene import mix, write_scene

RATE = 500_000
CENTRE = 868_130_000
WIDTHS = {"lora": 150_000, "sigfox": 192_000}
CHECKS = {"lora": "LoRa PHY CRC-16", "sigfox": "Sigfox CRC-16"}
CASES = [
    ("lora", 0.25, 20),
    ("lora", 1.10, 20),
    ("lora", 0.25, 60),
    ("sigfox", 0, 0),
    ("sigfox", 1.55, 0),
]


def _wave(mode, length, damage=None):
    if mode == "lora":
        payload = list(range(length))
        wave = lora.packet(payload, 12, 125_000, lora.PRIVATE_SYNC)
        if damage == "corrupt":
            other = lora.packet(payload[::-1], 12, 125_000, lora.PRIVATE_SYNC)
            wave[-100_000:] = other[-100_000:]
        base = 250_000
    else:
        # The first class E copy: no later replica can rescue this one.
        wave = srd.sigfox_wave(np.random.default_rng(7), 2.13, 100, (4,))[200:8480]
        if damage == "corrupt":
            wave[3600:] *= -1
        base = 4_000
    if damage == "truncated":
        wave = wave[: len(wave) * 3 // 4]
    return resample_poly(wave, RATE, base)


def _work(folder, mode, placements, *, seconds=6, damage=None):
    iq = mix([], CENTRE, RATE, seconds, np.random.default_rng(6), noise_rms=0.005, tilt_db=0)
    for onset, length in placements:
        wave = _wave(mode, length, damage)
        first = round(onset * RATE)
        iq[first : first + wave.size] += 0.4 * wave
    meta = write_scene(folder, "packets", iq, CENTRE, RATE)
    name = f"packet-{mode}"
    return decode.Work(
        folder / "packets.sigmf-meta",
        meta,
        parse([f"{CENTRE}:{WIDTHS[mode]}:{name}"]),
        0,
        False,
        folder,
        True,
        cache_types=(name,),
        cache_limit=40_000_000,
        raise_scan_errors=True,
    )


def _messages(output):
    rows, errors, _, _ = output
    assert not errors
    return [
        (minute, item)
        for (_, minute), row in rows.items()
        for kind, item in row.output
        if kind == "messages"
    ]


def _joined(work, mode):
    (request,) = work.requests
    parts = []
    stop = 0
    for _, _, channel, end in windows(work.path, work.meta, {request.tuning}):
        slices.quantise(channel)
        skip = round((stop / RATE - channel.times[0].start) * channel.rate_hz)
        parts.append(channel.iq[skip:])
        stop = end
    return list(listen_devices.packets(np.concatenate(parts), channel.rate_hz, mode))


@pytest.mark.parametrize(("mode", "onset", "length"), CASES)
def test_long_packet_matches_joined_control(tmp_path, mode, onset, length):
    work = _work(tmp_path, mode, [(onset, length)])
    [(control_onset, check, fields, _, _)] = _joined(work, mode)
    assert check == CHECKS[mode]
    messages = _messages(decode.scan(work, None))
    assert [item["check"] for _, item in messages] == [check], "harvest lost the checked payload"
    [(minute, item)] = messages
    assert minute == 0
    assert item["decoded"] == fields
    assert item["sample_offset"] / RATE == pytest.approx(control_onset, abs=0.015)


@pytest.mark.parametrize("mode", ["lora", "sigfox"])
@pytest.mark.parametrize("damage", ["truncated", "corrupt"])
def test_long_packet_damage_never_passes_payload_check(tmp_path, mode, damage):
    work = _work(tmp_path, mode, [(1.55, 60)], damage=damage)
    messages = _messages(decode.scan(work, None))
    if mode == "lora":
        [(_, item)] = messages
        assert item["check"] == "LoRa explicit header parity only"
        assert not item["decoded"]["payload_checked"]
    else:
        assert not messages


def test_long_packet_sigfox_phase_does_not_duplicate_the_onset(tmp_path):
    work = _work(tmp_path, "sigfox", [(2.001, 0)])
    output = decode.scan(work, None)
    [(_, item)] = _messages(output)
    assert item["check"] == CHECKS["sigfox"]
    assert item["sample_offset"] / RATE == pytest.approx(2.001, abs=0.015)

    # Two bank windows can date the same packet a few ms apart. A replay of
    # the second window must still defer to an earlier accepted estimate.
    cuts = {c["stop"]: c for row in output[0].values() for c in row.cuts}
    replay = replace(
        work,
        saved=tuple({**c, "warm_up": end != 4} for end, c in sorted(cuts.items())),
    )
    assert [r["sample_offset"] for _, r in _messages(decode.scan(replay, None))] == (
        [item["sample_offset"]] if item["sample_offset"] >= 2 * RATE else []
    )
    rows, errors, _, _ = decode.scan(replace(work, retain=False), None)
    assert not errors and sum(row.frames for row in rows.values()) == 1


def test_long_packet_replay_replaces_owner_only(tmp_path):
    work = _work(tmp_path, "lora", [(57.7, 20), (59.2, 60), (62.25, 20)], seconds=64)
    output = decode.scan(work, None)
    messages = _messages(output)
    assert [item["check"] for _, item in messages] == [CHECKS["lora"]] * 3
    assert [minute for minute, _ in messages] == [0, 0, 1]
    assert [item["decoded"]["payload_bytes"] for _, item in messages] == [20, 60, 20]
    for (_, item), onset in zip(messages, (57.7, 59.2, 62.25), strict=True):
        assert item["sample_offset"] / RATE == pytest.approx(onset, abs=0.005)
    query = "select event_key,sample_offset,check_kind,run from messages order by sample_offset"
    with store.connect(tmp_path, {}) as (db, run):
        claimed = store.claim(db, work.path, work.requests, 0, False, False, tmp_path, True, False)
        assert claimed is not None
        store.finish(db, run, claimed, *output)
        before = [tuple(row) for row in db.execute(query)]
        assert len(before) == 3
        cuts = {
            cut["stop"]: cut
            for (text,) in db.execute("select cut from intervals")
            if (cut := json.loads(text)).get("sigmf")
        }
        # With the first cut after the minute missing, a later cut cannot finish the body.
        # The preceding packet's onset lies in the target cut's bank overlap.
        (tmp_path / work.meta.file).unlink()
        gap = replace(
            work, saved=({**cuts[58], "warm_up": True}, cuts[60], {**cuts[64], "warm_up": True})
        )
        incomplete = decode.scan(gap, None)
        [(minute, partial)] = _messages(incomplete)
        assert minute == 0 and partial["check"] == "LoRa explicit header parity only"
        assert partial["decoded"]["payload_bytes"] == 60
        owner = replace(work, saved=({**cuts[60], "start": 58},))
        store.finish(db, run, owner, *incomplete)
        assert [r[2] for r in db.execute(query)] == [
            CHECKS["lora"],
            "LoRa explicit header parity only",
            CHECKS["lora"],
        ]
        # Permit a new replay, as for an interval checked by an older build.
        db.execute("delete from interval_work")
        db.commit()

    start = datetime.fromisoformat(work.meta.start)
    assert (
        main(
            [
                "backfill",
                "--data",
                str(tmp_path),
                "--reader",
                "packet-lora",
                "--read-from",
                "cache",
                "--from",
                (start + timedelta(seconds=59)).isoformat(),
                "--to",
                (start + timedelta(seconds=60)).isoformat(),
                "--apply",
            ]
        )
        == 0
    )
    with closing(sqlite3.connect(tmp_path / "harvest.db")) as db:
        after = db.execute(query).fetchall()
    assert [row[:3] for row in after] == [row[:3] for row in before]
    assert after[0] == before[0] and after[2] == before[2]
    assert after[1][3] != before[1][3]
