"""Synthetic DMR packets through the harvest bank and retained cuts."""

import argparse
import json
from dataclasses import replace
from unittest.mock import patch

import numpy as np
import pytest

from airsweeper.harvest import backfill, decode, parse, store
from airsweeper.harvest.stream import Filter
from airsweeper.synth.dmr_data import packet
from airsweeper.synth.scene import mix, write_scene

RATE = 48_000
CENTRE = 440_000_000
READER = "packet-dmr"
REQUESTS = parse([f"{CENTRE}:15000:{READER}"])


def _scene(folder, offsets, *, seconds=61, **options):
    rng = np.random.default_rng(12)
    tx = packet(rng, 7, **options)
    iq = mix([], CENTRE, RATE, seconds, rng, noise_rms=0.005)
    for offset in offsets:
        first = round(offset * RATE)
        iq[first : first + len(tx)] += 0.5 * tx
    meta = write_scene(folder, "packets", iq, CENTRE, RATE)
    return decode.Work(
        folder / "packets.sigmf-meta",
        meta,
        REQUESTS,
        0,
        False,
        folder,
        True,
        cache_types=(READER,),
        cache_limit=20_000_000,
        raise_scan_errors=True,
    )


def _checked(result):
    rows, errors, _, _ = result
    assert not errors
    return [
        (minute, item)
        for (_, minute), row in rows.items()
        for kind, item in row.output
        if kind == "messages"
    ]


def _busy(init, channel, *args, **kwargs):
    init(channel, *args, **kwargs)
    channel.busy = True


def _complete(result, offsets):
    items = _checked(result)
    assert len(items) == len(offsets), "each transmitted DMR header must be emitted once"
    assert sum(row.checked_words for row in result[0].values()) == len(offsets)
    assert sum(row.failures or 0 for row in result[0].values()) == 0
    for (minute, item), offset in zip(items, offsets, strict=True):
        # One 60 ms idle slot pair, then CACH and the first half of the header.
        sync = offset + 0.07375
        assert minute == int(sync // 60)
        assert abs(item["sample_offset"] - round(sync * RATE)) <= 2
        data = item["decoded"]
        assert data.get("message_check") == "CRC-32", "DMR packet lost its body at the cut"
        assert data["blocks"] == len(data["blocks_hex"]) == 3
        assert data["text"] == "synthetic message"
    return [
        (
            item["sample_offset"],
            item["utc"],
            item["decoded"]["frame_hex"],
            item["decoded"]["blocks_hex"],
        )
        for _, item in items
    ]


@pytest.mark.parametrize("offset", [58.85, 59.85, 59.90, 59.92, 59.93, 60.05])
def test_dmr_packet_owns_its_header_across_minute(tmp_path, offset):
    work = _scene(tmp_path, [offset], confirmed=True)
    _complete(decode.scan(work, None), [offset])


def test_dmr_packet_busy_bank_and_selected_replay_keep_identity(tmp_path):
    # The first copy lies in the ordinary busy-bank overlap; the second crosses a minute.
    offsets = [55.85, 59.90]
    work = _scene(tmp_path, offsets, confirmed=True)
    ordinary = decode.scan(work, None)
    init = Filter.__init__
    with patch.object(Filter, "__init__", lambda channel, *a, **k: _busy(init, channel, *a, **k)):
        busy = decode.scan(work, None)
    assert _complete(busy, offsets) == _complete(ordinary, offsets)

    with store.connect(tmp_path, {}) as (db, run):
        claimed = store.claim(db, work.path, REQUESTS, 0, False, False, tmp_path, True, False)
        assert claimed is not None
        store.finish(db, run, claimed, *busy)
        query = "select event_key,sample_offset,text from messages order by sample_offset"
        expected = db.execute(query).fetchall()
        cuts = [
            json.loads(row[0])
            for row in db.execute("select cut from intervals order by sample_offset")
        ]
        owner = next(c for c in cuts if c["stop"] == 60)
        selected = replace(work, saved=(owner,))
        args = argparse.Namespace(reader=READER, read_from="cache", slices=None)
        replay = backfill.history(selected, db, args, backfill.Plan())
        assert replay is not None
        output = decode.scan(replay, None)
        assert _complete(output, [offsets[-1]]) == _complete(busy, offsets)[-1:]
        previous = next(c for c in cuts if c["stop"] == 56)
        without_right = replace(selected, saved=({**previous, "warm_up": True}, owner))
        partial = decode.scan(without_right, None)
        [(_, item)] = _checked(partial)
        assert item["decoded"]["blocks"] == 3
        assert "message_check" not in item["decoded"]
        assert "blocks_hex" not in item["decoded"]

        # Simulate an older store with the checked header but no body.
        db.execute("delete from messages where sample_offset=?", (expected[-1][1],))
        selected = replace(selected, saved=({**owner, "start": previous["stop"]},))
        store.finish(db, run, selected, *partial)
        before = db.execute(query).fetchall()
        assert [tuple(row) for row in before] == [tuple(expected[0]), (*expected[1][:2], None)]
        store.finish(db, run, selected, *output)
        assert db.execute(query).fetchall() == expected


def test_dmr_packet_finishes_after_more_than_one_busy_cut(tmp_path):
    work = _scene(tmp_path, [59.88], seconds=67, confirmed=True, service=(3000, bytes(860), False))
    work = replace(work, checkpoint=True)
    init = Filter.__init__
    with patch.object(Filter, "__init__", lambda channel, *a, **k: _busy(init, channel, *a, **k)):
        result = decode.scan(work, None)
        replay = decode.scan(work, None)
    [(minute, item)] = _checked(result)
    assert minute == 0 and item["passed"]
    assert item["decoded"].get("message_check") == "CRC-32"
    assert len(item["decoded"]["blocks_hex"]) == 90
    assert sum(row.checked_words for row in result[0].values()) == 1
    assert _checked(replay) == [(minute, item)]


@pytest.mark.parametrize("damage", ["block", "message"])
def test_dmr_packet_bad_checks_stay_header_only(tmp_path, damage):
    work = _scene(tmp_path, [59.85], confirmed=True, damage=damage)
    result = decode.scan(work, None)
    [(minute, item)] = _checked(result)
    data = item["decoded"]
    assert minute == 0 and item["passed"] and data["blocks"] == 3
    assert not {"message_check", "blocks_hex", "text"}.intersection(data)


def test_dmr_packet_protected_body_stays_metadata_only(tmp_path):
    work = _scene(tmp_path, [59.88], udt=True, protected=True)
    [(minute, item)] = _checked(decode.scan(work, None))
    assert minute == 0 and item["passed"]
    data = item["decoded"]
    assert data["protected"] and data["type"] == "UDT"
    assert set(data) <= {
        "protected",
        "type",
        "slot_type",
        "slot",
        "colour",
        "level_db",
        "width_hz",
        "crc",
    }
