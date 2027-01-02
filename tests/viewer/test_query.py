"""What was typed, read into a filter. All names and numbers are invented."""

from __future__ import annotations

from typing import Any

import pytest

from airsweeper.viewer import fields
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.query import Filter, parse
from airsweeper.viewer.query.parse import NAMES

ONE = {"frequencies": [{"hz": 153025000, "tolerance": 0}]}


def word(*texts: str) -> dict[str, Any]:
    return {"words": [{"text": text} for text in texts]}


def band(low: float, high: float) -> dict[str, Any]:
    return {"frequencies": [{"low": low, "high": high}]}


# Generate the parser examples from a unit grid, not from a map.
_GRID = list(range(-2, 3))
_BOX = [_GRID[0], _GRID[1], _GRID[-1], _GRID[-2]]
_ORIGIN = [_GRID[2]] * 2
_CENTRE = ",".join(map(str, _ORIGIN))


GOOD = {
    "": {},
    "   ": {},
    # One frequency in every way that the issue names, and a few more.
    "153.025": ONE,
    "153.025 MHz": ONE,
    "153.025MHz": ONE,
    "153.025 mhz": ONE,
    "153025000": ONE,
    "153025000 Hz": ONE,
    "153025 kHz": ONE,
    "0.153025 GHz": ONE,
    "freq:153.025": ONE,
    "freq=153.025": ONE,
    "FREQ:153.025": ONE,
    "freq:153025000": ONE,
    "freq:153.025 MHz": ONE,
    "freq:153.025000": ONE,
    "freq:446": {"frequencies": [{"hz": 446000000, "tolerance": 0}]},
    "153.025 153.025": ONE,
    "freq:153.025~5kHz": {"frequencies": [{"hz": 153025000, "tolerance": 5000}]},
    "freq:153.025+-5kHz": {"frequencies": [{"hz": 153025000, "tolerance": 5000}]},
    "freq:153.025±500Hz": {"frequencies": [{"hz": 153025000, "tolerance": 500}]},
    "freq:153..154": band(153000000, 154000000),
    "freq:153-154": band(153000000, 154000000),
    "freq:153-154MHz": band(153000000, 154000000),
    "freq:153000-154000kHz": band(153000000, 154000000),
    "freq>=153 freq<154": band(153000000, 154000000),
    "freq<154 freq>=153": band(153000000, 154000000),
    "freq>153": {"frequencies": [{"above": 153000000}]},
    "freq<=153": {"frequencies": [{"upto": 153000000}]},
    "freq:153.025,160..161": {
        "frequencies": [
            {"hz": 153025000, "tolerance": 0},
            {"low": 160000000, "high": 161000000},
        ]
    },
    # Words and phrases. Points, slashes and dashes stay.
    "kettle": word("kettle"),
    "blue kettle": word("blue", "kettle"),
    '"blue kettle"': word("blue kettle"),
    '"blue kettle" boat': word("blue kettle", "boat"),
    "kettle kettle": word("kettle"),
    "EX-101": word("EX-101"),
    "EX/101 EX.10": word("EX/101", "EX.10"),
    "12345": word("12345"),
    '"153.025"': word("153.025"),
    '"153025000"': word("153025000"),
    '"type:dmr"': word("type:dmr"),
    '"OR"': word("OR"),
    '"-kettle"': word("-kettle"),
    "blue -kettle": {**word("blue"), "exclude_words": [{"text": "kettle"}]},
    '-tag:"Not right" -type:dmr,tetra': {
        "exclude_tags": ["Not right"],
        "exclude_types": ["dmr", "tetra"],
    },
    "kett* -text:bl?e": {
        "words": [{"text": "kett*", "wildcard": True}],
        "exclude_words": [{"text": "bl?e", "place": "text", "wildcard": True}],
    },
    '"kett*"': word("kett*"),
    f"bbox:{','.join(map(str, _BOX))} near:{_CENTRE},3": {"bbox": _BOX, "near": [*_ORIGIN, 3]},
    "192.0.2.1": word("192.0.2.1"),
    "naïve": word("naïve"),
    "note:kettle": {"words": [{"text": "kettle", "place": "note"}]},
    'said:"blue kettle"': {"words": [{"text": "blue kettle", "place": "said"}]},
    'name:"Bus depot"': {"words": [{"text": "Bus depot", "place": "name"}]},
    # Identities.
    "id:EX-101": {"identities": [{"value": "EX-101"}]},
    'id:"EX 101"': {"identities": [{"value": "EX 101"}]},
    "id:dmr-radio::EX-101": {"identities": [{"id": "dmr-radio::EX-101"}]},
    "dmr-radio::EX-101": {"identities": [{"id": "dmr-radio::EX-101"}]},
    "id:dmr-radio:EX-net:EX-1": {"identities": [{"id": "dmr-radio:EX-net:EX-1"}]},
    "dmr-radio:EX-net:EX-1": {"identities": [{"id": "dmr-radio:EX-net:EX-1"}]},
    "ip::192.0.2.1": {"identities": [{"id": "ip::192.0.2.1"}]},
    "id:EX-101 role:sender": {"identities": [{"value": "EX-101"}], "roles": ["sender"]},
    "role:sender,group id:EX-1": {
        "identities": [{"value": "EX-1"}],
        "roles": ["sender", "group"],
    },
    # Buttons as text.
    "type:dmr": {"types": ["dmr"]},
    "type:dmr,tetra": {"types": ["dmr", "tetra"]},
    "type:dmr type:tetra": {"types": ["dmr", "tetra"]},
    "kind:calls": {"kinds": ["call"]},
    "kind:call,message": {"kinds": ["call", "message"]},
    "check:none": {"checks": ["none"]},
    "check:failed": {"checks": ["failed"]},
    "receiver:EX-Receiver-1": {"receivers": ["EX-Receiver-1"]},
    "decoder:example/1": {"decoders": ["example/1"]},
    "frame:registration": {"frame_types": ["registration"]},
    "modulation:fsk": {"modulations": ["fsk"]},
    "signal_group:EX-U9": {"signal_groups": ["EX-U9"]},
    "tag:wrong": {"tags": ["wrong"]},
    'tag:"not right" tag:old': {"tags": ["not right", "old"]},
    "has:note has:audio": {"has": ["note", "audio"]},
    "encrypted:yes": {"encrypted": True},
    "encrypted:no": {"encrypted": False},
    "routine:yes": {"routine": True},
    # Numbers.
    "snr>=30": {"snr_db": {"low": 30}},
    "snr:30": {"snr_db": {"low": 30, "upto": 30}},
    "snr:20..30": {"snr_db": {"low": 20, "high": 30}},
    "snr:20..": {"snr_db": {"low": 20}},
    "snr:..30 dB": {"snr_db": {"high": 30}},
    "snr>=20 snr<30": {"snr_db": {"low": 20, "high": 30}},
    "level<-60.5": {"level_db": {"high": -60.5}},
    "level:-70..-60": {"level_db": {"low": -70, "high": -60}},
    "width>12.5kHz": {"width_hz": {"above": 12500}},
    "length<=5s": {"seconds": {"upto": 5}},
    "length:500ms": {"seconds": {"low": 0.5, "upto": 0.5}},
    "length>2 min": {"seconds": {"above": 120}},
    # Decoder fields. A name that is also a filter needs "field." in front.
    "opcode:4": {"fields": [{"name": "opcode", "value": "4"}]},
    "field.kind:x": {"fields": [{"name": "kind", "value": "x"}]},
    "field.header.length:12": {"fields": [{"name": "header.length", "value": "12"}]},
    'variant:"a b"': {"fields": [{"name": "variant", "value": "a b"}]},
    # Times are in London unless they say otherwise. In October a day there had 25 hours.
    "on:2025-10-26": {
        "from": "2025-10-25T23:00:00.000000Z",
        "to": "2025-10-27T00:00:00.000000Z",
    },
    "from:2025-07-01T12:00": {"from": "2025-07-01T11:00:00.000000Z"},
    "from:2025-01-01T12:00Z to:2025-01-01T14:00+01:00": {
        "from": "2025-01-01T12:00:00.000000Z",
        "to": "2025-01-01T13:00:00.000000Z",
    },
    "to:2025-07-01": {"to": "2025-06-30T23:00:00.000000Z"},
    "kettle type:pocsag 153.025 check:failed": {
        **word("kettle"),
        **ONE,
        "types": ["pocsag"],
        "checks": ["failed"],
    },
}


@pytest.mark.parametrize("text", GOOD)
def test_reads(text: str) -> None:
    given, read = parse(text)
    assert given.json() == GOOD[text]
    assert Filter.read(given.json()) == given
    for part in read:
        start, end = part["at"]
        assert part["text"] == text[start:end]
        assert part["says"]
        Filter.read({"identities": [{"value": "EX-1"}], **part["filter"]})
    assert bool(read) == bool(GOOD[text])


# What is wrong, a word of the message, and the place of the mistake.
BAD = {
    '"blue kettle': ("not closed", 0, 12),
    'boat "blue': ("not closed", 5, 10),
    'type:"dmr': ("not closed", 5, 9),
    '"blue"kettle': ("space", 6, 7),
    'blue"kettle': ("start", 4, 5),
    "kettle typo:dmr": ("no filter called typo. Did you mean type", 7, 15),
    "http://ex": ("no filter called http", 0, 9),
    "kettle type:": ("what type should be", 7, 12),
    'type:""': ("what type should be", 0, 7),
    "kind:bird": ("call, message, frame, signal", 0, 9),
    "check:maybe": ("passed, failed, none", 0, 11),
    "has:wings": ("audio, note", 0, 9),
    "encrypted:maybe": ("yes or no", 0, 15),
    "type>dmr": ("Only type:", 0, 8),
    "opcode>4": ("Only opcode:", 0, 8),
    "blue -kind:bird": ("call, message, frame, signal", 5, 15),
    "*kettle": ("wildcard", 0, 7),
    f"near:{_CENTRE},-1": ("positive", 0, 11),
    f"bbox:{_GRID[2]},2,1,1": ("north", 0, 12),
    f"near:{_GRID[2]},181,1": ("latitude", 0, 12),
    f"near:{_CENTRE},nan": ("finite", 0, 12),
    "blue OR": ("both sides", 5, 7),
    "blue ...": ("no letter or digit", 5, 8),
    "freq:abc": ("Write a frequency", 0, 8),
    "freq:12500": ("Add MHz, kHz or Hz", 0, 10),
    "freq:154..153": ("below its upper edge", 0, 13),
    "freq:153..153": ("below its upper edge", 0, 13),
    "freq>=154 freq<153": ("below its upper edge", 0, 18),
    "freq>=153 freq>154": ("given twice", 10, 18),
    "freq:1..2..3": ("Write a frequency", 0, 12),
    "freq:-5": ("whole numbers", 0, 7),
    "153.0250005": ("smaller than 1 Hz", 0, 11),
    "snr:loud": ("number or a range", 0, 8),
    "snr:1..2..3": ("number or a range", 0, 11),
    "snr:..": ("number or a range", 0, 6),
    "snr:30..20": ("below its upper edge", 0, 10),
    "snr>3 snr>4": ("given twice", 6, 11),
    "length:5kHz": ("number or a range", 0, 11),
    "role:sender": ("needs an identity", 0, 11),
    "recording:abc": ("hexadecimal", 0, 13),
    "on:2025-02-30": ("Write a time", 0, 13),
    "on:2025-02-01T10:00": ("Write a day", 0, 19),
    "from:yesterday": ("Write a time", 0, 14),
    "from:2025-01-02 to:2025-01-01": ("before its end", 0, 29),
    "encrypted:yes encrypted:no": ("given twice", 14, 26),
}


@pytest.mark.parametrize("text", BAD)
def test_says_what_is_wrong_and_where(text: str) -> None:
    with pytest.raises(Problem) as caught:
        parse(text)
    error = caught.value.body["error"]
    message, start, end = BAD[text]
    assert error["code"] == "bad_query"
    assert message in str(error["message"])
    assert error["at"] == [start, end]


def test_a_tolerance_is_said() -> None:
    assert "both sides" not in parse("153.025")[1][0]["says"]
    assert "with 5 kHz on both sides" in parse("freq:153.025~5kHz")[1][0]["says"]


def test_limits() -> None:
    for text in ("a" * 3000, " ".join(f"word{n}" for n in range(11))):
        with pytest.raises(Problem):
            parse(text)
    with pytest.raises(Problem) as caught:
        parse("kettle", "Nowhere/Land")
    assert caught.value.body["error"]["code"] == "bad_zone"


@pytest.mark.parametrize(
    "value",
    [
        [],
        "{",
        {"word": []},
        {"words": "kettle"},
        {"words": ["kettle"]},
        {"words": [{"text": "kettle", "color": 1}]},
        {"words": [{}]},
        {"words": [{"text": "kettle", "place": "attic"}]},
        {"words": [{"text": "a\0b"}]},
        {"mode": "roughly"},
        {"identities": [{}]},
        {"identities": [{"id": "a::b", "value": "b"}]},
        {"frequencies": [{}]},
        {"frequencies": [{"hz": 1.5}]},
        {"frequencies": [{"hz": True}]},
        {"frequencies": [{"hz": 5, "tolerance": -1}]},
        {"snr_db": {"low": "5"}},
        {"snr_db": {"low": 1, "above": 1}},
        {"snr_db": {"low": float("nan")}},
        {"snr_db": 30},
        {"from": "2025-01-01T10:00"},
        {"from": 5},
        {"encrypted": "yes"},
        {"routine": 1},
        {"types": "dmr"},
        {"types": [5]},
        {"types": ["a"] * 101},
        {"fields": [{"name": "a b", "value": 1}]},
        {"fields": [{"name": "a", "value": None}]},
        {"fields": [{"name": "a", "value": [1]}]},
    ],
)
def test_a_filter_checks_itself(value: Any) -> None:
    with pytest.raises(Problem):
        Filter.read(value)


def test_box_and_buttons() -> None:
    box, _ = parse("kettle type:dmr")
    both = box.join(Filter.read({"words": [{"text": "boat"}], "types": ["dmr"], "routine": True}))
    assert both.json() == {**word("kettle", "boat"), "types": ["dmr"], "routine": True}
    with pytest.raises(Problem) as caught:
        box.join(Filter.read({"types": ["tetra"]}))
    assert caught.value.body["error"]["code"] == "set_twice"
    fuzzy = box.join(Filter.read({"mode": "fuzzy"}))
    assert fuzzy.mode == "fuzzy"


def test_every_named_field_can_be_typed() -> None:
    for name in fields.KNOWN:
        given, _ = parse(f"field.{name}:1")
        assert given.json() == {"fields": [{"name": name, "value": "1"}]}
        if name not in NAMES:
            assert parse(f"{name}:1")[0] == given
