"""A successful reader may cover just one of several bursts on its channel."""

import pytest

from airsweeper.harvest import decode, events, parse
from airsweeper.synth.scene import Placement
from tests.helpers import record, tone


@pytest.mark.parametrize("reader", ["packet-dmr", "packet-sensor-rtl433", "mpt"])
def test_one_packet_does_not_hide_a_later_burst(tmp_path, monkeypatch, reader):
    centre = 200_000_000
    meta, source = record(
        tmp_path,
        [Placement(tone(), centre, 38, start_s=t, seconds=0.12) for t in (0.15, 0.55)],
        seconds=1,
        centre_hz=centre,
        rate_hz=200_000,
    )
    source.close()

    def packet(meta, channel, name, retain, **kwargs):
        item = events.stamp(meta, channel, name, name, 0.12)
        item.update(passed=True, check="CRC", duration_s=0.06)
        return [("messages", item)], None

    monkeypatch.setattr(events, "packets", packet)
    plan = parse([f"{centre}:15000:{reader}"])
    path = (tmp_path / meta.file).with_suffix(".sigmf-meta")
    work = decode.Work(path, meta, plan, 0, False, tmp_path, True)
    rows, errors, _, _ = decode.scan(work, None)
    assert not errors
    result = rows[plan[0], 0]
    assert result.frames == 1
    bursts = [r for kind, r in result.output if kind == "observations"]
    assert len(bursts) == 1
    assert bursts[0]["mode"] == "unknown"
    assert bursts[0]["sample_offset"] / meta.rate_hz == pytest.approx(0.55, abs=0.01)


def test_coverage_across_readers_and_windows():
    """Use final call lengths and true packet times, never search bounds."""
    rate = 100_000
    centre = 200_000_000

    def burst(at, frequency=centre):
        return "observations", {
            "sample_offset": at,
            "frequency_hz": frequency,
            "timing": "energy",
            "length_samples": 1000,
            "mode": "unknown",
        }

    early = burst(0)
    other = burst(8000, centre + 100_000)
    late = burst(70_000)
    search = burst(90_000)
    signals = decode.Result(output=[early, burst(8000), other, burst(54_000), late, search])
    packet = {
        "sample_offset": 8500,
        "frequency_hz": centre,
        "passed": True,
        "decoder": "packet-dmr",
    }
    reader = decode.Result(
        output=[
            ("messages", packet),
            (
                "messages",
                {**packet, "sample_offset": 0, "length_samples": rate, "timing": "window"},
            ),
            ("messages", {**packet, "sample_offset": 70_000, "passed": False}),
            ("calls", {"sample_offset": 40_000, "frequency_hz": centre, "length_samples": 20_000}),
        ]
    )
    events.remove_covered([signals, reader], rate)
    assert signals.output == [early, other, late, search]
    assert len(reader.output) == 4


def test_separated_packet_in_the_same_paging_search_range():
    signals = decode.Result(
        output=[
            (
                "observations",
                {
                    "mode": "unknown",
                    "timing": "energy",
                    "frequency_hz": 100,
                    "sample_offset": at,
                    "length_samples": 10,
                },
            )
            for at in (10, 800)
        ]
    )
    page = decode.Result(
        output=[
            (
                "messages",
                {
                    "frequency_hz": 100,
                    "passed": True,
                    "sample_offset": 15,
                    "length_samples": 1000,
                    "time_basis": "address",
                },
            )
        ]
    )
    events.remove_covered([signals, page], 1000)
    assert [item["sample_offset"] for _, item in signals.output] == [800]


def test_checked_flex_phase_covers_interleaved_words_but_not_next_burst():
    signals = decode.Result(
        output=[
            (
                "observations",
                {
                    "mode": "unknown",
                    "timing": "energy",
                    "frequency_hz": 100,
                    "sample_offset": at,
                    "length_samples": 10,
                },
            )
            for at in (1500, 2100)
        ]
    )
    phase = decode.Result(
        output=[
            (
                "messages",
                {
                    "frequency_hz": 100,
                    "passed": True,
                    "sample_offset": 15,
                    "length_samples": 1000,
                    "time_basis": "frame",
                    "decoder": "packet-flex",
                },
            )
        ]
    )
    events.remove_covered([signals, phase], 1000)
    assert [item["sample_offset"] for _, item in signals.output] == [2100]
