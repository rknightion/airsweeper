"""The naming rules, one by one, with made-up evidence."""

from __future__ import annotations

import pytest

from airsweeper.model import Candidate, Certainty, Evidence, Fact, Measurements, Span
from airsweeper.naming import bandplan_evidence, check, name
from airsweeper.packs import Band, BandPlan
from airsweeper.taxonomy import Quality, SignalType, Taxonomy

L, M, D = Certainty.LIKELY, Certainty.MEASURED, Certainty.DECODED


def _types() -> Taxonomy:
    def one(
        name: str,
        kind: str = "signal",
        parent: str | None = None,
        general: bool = False,
        timing: bool = False,
        settings: bool = False,
        told_by: str = "",
    ) -> SignalType:
        return SignalType(
            name,
            name,
            "x",
            kind,
            "",
            parent,
            widths_hz=(5000, 12_000),
            waveform=frozenset({"carrier"}),
            general=general,
            timing=timing,
            settings=settings,
            told_by=told_by,
        )

    items = [
        one("radio"),
        one("dmr", parent="radio", told_by="marker"),
        one("trunk", parent="dmr"),
        one("other"),
        one("comb", "interference"),
        one("carrier", "interference"),
        one("new"),
        one("device"),
        one("fsk", parent="device", general=True),
        one("alarm", parent="device", told_by="decoder"),
        one("regular", timing=True),
        one("network", parent="other", settings=True),
    ]
    good = {item.id: Quality(experimental=item.id == "new") for item in items}
    return Taxonomy({item.id: item for item in items}, good)


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ([], (None, Certainty.UNKNOWN, False)),
        ([("dmr", M, 0.5), ("other", L, 0.9)], ("dmr", M, False)),
        ([("other", L, 0.9), ("dmr", D, 0.1)], ("dmr", D, False)),
        ([("radio", M, 0.9), ("dmr", M, 0.2)], ("dmr", M, False)),  # a child says more
        ([("dmr", M, 0.6), ("other", M, 0.4)], ("dmr", M, True)),
        ([("dmr", M, 0.9), ("comb", M, 0.1)], ("comb", M, True)),  # a tie goes to interference
        ([("dmr", D, 0.1), ("comb", M, 0.9)], ("dmr", D, False)),
        ([("carrier", M, 0.9), ("dmr", M, 0.1)], ("dmr", M, False)),
        ([("carrier", M, 0.9), ("dmr", L, 0.1)], ("carrier", M, False)),
        ([("new", D, 0.9)], ("new", L, False)),
        ([("fsk", M, 0.9), ("dmr", M, 0.1)], ("dmr", M, False)),  # exact beats general
        ([("regular", M, 0.9)], ("regular", M, False)),
        ([("regular", M, 0.9), ("fsk", L, 0.1)], ("fsk", L, False)),  # any name beats a rhythm
        ([("fsk", M, 0.9), ("dmr", L, 0.1)], ("fsk", M, False)),
        ([("fsk", M, 0.9), ("alarm", L, 0.1)], ("alarm", L, False)),  # the same kind of thing
        ([("fsk", M, 0.9), ("comb", L, 0.1)], ("fsk", M, False)),
        ([("other", M, 0.9), ("network", L, 0.0)], ("network", L, False)),  # more exact, less sure
        ([("dmr", M, 0.9), ("other", M, 0.8), ("network", L, 0.0)], ("dmr", M, True)),
        ([("dmr", D, 0.9), ("network", L, 0.0)], ("dmr", D, False)),  # its parent did not win
        (
            [("radio", M, 0.9), ("dmr", L, 0.1)],
            ("radio", M, False),
        ),  # any other child must prove itself
    ],
)
def test_rules(evidence: list, expected: tuple) -> None:
    named = name([Evidence(t, c, s) for t, c, s in evidence], _types())
    assert (named.type, named.certainty, named.disputed) == expected


def test_a_cap_is_marked() -> None:
    assert name([Evidence("new", D, 1.0)], _types()).capped
    assert not name([Evidence("dmr", D, 1.0)], _types()).capped


@pytest.mark.parametrize(
    ("type_id", "certainty", "basis"),
    [
        ("dmr", D, "checksum"),
        ("dmr", M, "marker"),
        ("new", D, "checksum"),  # shown as likely, but this is still what it rests on
        ("alarm", D, "decoder"),
        ("other", M, None),
    ],
)
def test_what_a_name_rests_on(type_id: str, certainty: Certainty, basis: str | None) -> None:
    assert name([Evidence(type_id, certainty, 1.0)], _types()).basis == basis


def test_only_declared_facts_and_wanted_content_get_through() -> None:
    said = Evidence(
        "dmr",
        D,
        1.0,
        {"colour": 3, "slot": 99, "caller": "someone", "carries": "voice"},
        content=("hello",),
    )
    facts = {"colour": Fact("", 0, 15), "slot": Fact("", 1, 2)}
    assert check(said, ("dmr",), facts, (), _types()).facts == {"colour": 3, "carries": "voice"}
    assert check(said, ("dmr",), facts, (), _types()).content == ()
    assert check(said, ("dmr",), facts, ("radio",), _types()).content == ("hello",)
    with pytest.raises(ValueError, match="undeclared"):
        check(said, ("other",), facts, (), _types())


def test_the_band_plan_needs_the_waveform_to_agree() -> None:
    plan = BandPlan("x", (Band(100_000_000, 101_000_000, "b", ("dmr",), 12_500),))
    spans = (Span(0, 1),)
    c = Candidate(0, 100_496_000, 100_504_000, 100_500_000, 20, 20, 1, spans)
    fits = Measurements(
        8000,
        burst_s=0.0,
        repeat_s=None,
        envelope_cv=0.1,
        carrier_fraction=0.5,
        deviation_hz=100,
        levels=1,
        line_hz=None,
        line_db=0,
        waveform=frozenset({"carrier"}),
    )
    found, hint = bandplan_evidence(c, fits, plan, _types())
    assert found is not None
    assert (found.type, found.certainty, hint) == ("dmr", L, None)
    found, hint = bandplan_evidence(c, None, plan, _types())
    assert (found, hint) == (None, "dmr")
    off_raster = Candidate(0, 100_501_000, 100_509_000, 100_505_000, 20, 20, 1, spans)
    assert bandplan_evidence(off_raster, fits, plan, _types()) == (None, None)


@pytest.mark.parametrize(
    ("value", "fits"),
    [
        ("3 0 - 1", True),
        ("12", True),
        ("", False),
        ("3  0", False),
        ("3 0 x", False),
        ("1234", False),
        ("3 0\n", False),
        (3, False),
        (" ".join(["7"] * 1000), True),
        (" ".join(["7"] * 1001), False),
    ],
)
def test_a_row_of_numbers_holds_nothing_else(value: object, fits: bool) -> None:
    # a decoded message must not get into the catalogue by way of this fact
    assert Fact(numbers=True).allows(value) is fits
