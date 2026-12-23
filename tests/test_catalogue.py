"""Storing results, joining them into signals, and grouping the unknown ones."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from airsweeper.catalogue import Analysis, Catalogue, Observed
from airsweeper.model import Candidate, Certainty, Evidence, Finding, Measurements, Span
from airsweeper.naming import Named
from airsweeper.sigmf import Meta

M = Certainty.MEASURED


def heard(
    hz: int,
    type_id: str | None = None,
    width: int = 8000,
    certainty: Certainty = M,
    teeth: tuple[int, ...] = (),
) -> Observed:
    c = Candidate(
        0, hz - width // 2, hz + width // 2, hz, 20.0, 22.0, 1.0, (Span(0, 5),), teeth=teeth
    )
    named = Named(type_id, certainty if type_id else Certainty.UNKNOWN)
    findings = (
        (Finding("d", 1, Evidence(type_id, certainty, 0.5, {"level": 1})),) if type_id else ()
    )
    return Observed(
        c,
        named,
        Measurements(
            width * 0.9,
            burst_s=0.0,
            repeat_s=None,
            envelope_cv=0.1,
            carrier_fraction=0.5,
            deviation_hz=100,
            levels=1,
            line_hz=None,
            line_db=0,
            waveform=frozenset({"carrier"}),
        ),
        findings,
        examined=True,
    )


def analysed(*items: Observed) -> Analysis:
    return Analysis("test", 1, 1.0, -90.0, 0.0, 0, (), items)


def recording(catalogue: Catalogue, number: int, centre: int = 446_000_000) -> int:
    start = f"2026-01-01T00:00:{number:02}Z"
    return catalogue.add_recording(
        Meta(f"r{number}", "ci8", 2_400_000, centre, 24_000_000, start, "x", frames=(0,)), 100
    )


@pytest.fixture
def catalogue(tmp_path: Path) -> Catalogue:
    return Catalogue(tmp_path / "catalogue.db")


def test_storing_twice_changes_nothing(catalogue: Catalogue) -> None:
    first = recording(catalogue, 1)
    counts = []
    for _ in range(2):
        catalogue.store(first, analysed(heard(446_006_250, "nfm-voice"), heard(446_100_000)))
        tables = ("observation", "evidence", "signal", "signal_type", "analysis")
        counts.append([catalogue.rows(f"SELECT count(*) FROM {t}")[0][0] for t in tables])
        ids = [tuple(r) for r in catalogue.rows("SELECT id, centre_hz FROM signal ORDER BY id")]
    assert counts == [[2, 1, 2, 1, 1]] * 2
    assert ids == [(1, 446_006_250), (2, 446_100_000)]


def test_a_signal_heard_again_is_one_signal_with_every_type(catalogue: Catalogue) -> None:
    catalogue.store(recording(catalogue, 1), analysed(heard(446_006_250, "nfm-voice")))
    catalogue.store(recording(catalogue, 2), analysed(heard(446_006_900, "am-voice")))
    catalogue.store(recording(catalogue, 3), analysed(heard(446_006_300, "nfm-voice")))
    rows = catalogue.rows("SELECT * FROM signal")
    assert [(r["type"], r["visits"]) for r in rows] == [("nfm-voice", 3)]
    types = catalogue.rows("SELECT type, visits FROM signal_type ORDER BY type")
    assert [tuple(r) for r in types] == [("am-voice", 1), ("nfm-voice", 2)]


def test_a_network_named_by_its_settings_stands_in_for_its_parent(catalogue: Catalogue) -> None:
    likely = Certainty.LIKELY
    hz = 869_618_000
    catalogue.store(recording(catalogue, 1), analysed(heard(hz, "lora", 62_000)))
    catalogue.store(recording(catalogue, 2), analysed(heard(hz, "lora", 62_000)))
    catalogue.store(recording(catalogue, 3), analysed(heard(hz, "meshcore", 62_000, likely)))
    # an ordinary guess still does not count beside something measured
    catalogue.store(recording(catalogue, 4), analysed(heard(hz, "ook-device", 62_000, likely)))
    rows = catalogue.rows("SELECT type, certainty, visits FROM signal")
    assert [tuple(r) for r in rows] == [("meshcore", likely, 4)]
    types = catalogue.rows("SELECT type FROM signal_type ORDER BY type")
    assert [r["type"] for r in types] == ["lora", "meshcore"]


def test_a_name_by_settings_replaces_only_the_measured_type_that_won(catalogue: Catalogue) -> None:
    kinds = [("meshtastic", M)] * 10 + [("lora", M), ("lorawan", Certainty.LIKELY)]
    for number, (kind, certainty) in enumerate(kinds):
        item = heard(868_100_000, kind, 125_000, certainty)
        catalogue.store(recording(catalogue, number), analysed(item))
    main = "SELECT type, certainty FROM signal"
    assert [tuple(r) for r in catalogue.rows(main)] == [("meshtastic", M)]
    # once plain LoRa has been heard most often, its own network takes its place
    for number in range(20, 31):
        catalogue.store(recording(catalogue, number), analysed(heard(868_100_000, "lora", 125_000)))
    assert [tuple(r) for r in catalogue.rows(main)] == [("lorawan", Certainty.LIKELY)]


def test_order_does_not_matter(tmp_path: Path) -> None:
    items = {
        1: heard(446_000_000, "nfm-voice"),
        2: heard(446_001_400),
        3: heard(446_002_800, "am-voice"),
        4: heard(446_025_000),
    }
    results = set()
    for number, order in enumerate(itertools.permutations(items)):
        catalogue = Catalogue(tmp_path / f"{number}.db")
        ids = {n: recording(catalogue, n) for n in items}
        for n in order:
            catalogue.store(ids[n], analysed(items[n]))
        rows = catalogue.rows("SELECT centre_hz, type, visits FROM signal ORDER BY centre_hz")
        results.add(tuple(tuple(r) for r in rows))
    assert len(results) == 1


def test_combs_with_the_same_spacing_are_one_signal(catalogue: Catalogue) -> None:
    for number, shift in ((1, 0), (2, 700_000)):
        teeth = tuple(446_000_000 + shift + n * 70_000 for n in range(12))
        comb = heard(teeth[5], "comb-steady", width=800_000, teeth=teeth)
        catalogue.store(recording(catalogue, number), analysed(comb))
    assert len(catalogue.rows("SELECT * FROM signal")) == 1


def test_hoppers_with_one_spacing_stay_apart_unless_they_share_a_range(
    catalogue: Catalogue,
) -> None:
    def hopper(low: int, places: range) -> Observed:
        teeth = tuple(low + n * 50_000 for n in places)
        middle, width = (teeth[0] + teeth[-1]) // 2, teeth[-1] - teeth[0]
        return heard(middle, "hopping", width=width, teeth=teeth)

    # the second visit misses the channels at one end, and the last hopper is another system
    visits = ((865_000_000, range(24)), (865_000_000, range(6, 24)), (868_000_000, range(24)))
    for number, (low, places) in enumerate(visits, 1):
        catalogue.store(recording(catalogue, number), analysed(hopper(low, places)))
    rows = catalogue.rows("SELECT visits FROM signal ORDER BY centre_hz")
    assert [r["visits"] for r in rows] == [2, 1]


def test_unknown_signals_that_look_alike_are_grouped(catalogue: Catalogue) -> None:
    places = [heard(446_000_000 + n * 100_000) for n in range(3)]
    other = heard(446_700_000, width=60_000)
    catalogue.store(recording(catalogue, 1), analysed(*places, other))
    assert [r["size"] for r in catalogue.rows("SELECT size FROM unknown_group")] == [3]


def test_three_failures_give_up(catalogue: Catalogue) -> None:
    one = recording(catalogue, 1)
    assert [catalogue.failed(one, "prepared", "x") for _ in range(3)] == [False, False, True]


def test_a_newer_catalogue_is_refused(tmp_path: Path) -> None:
    catalogue = Catalogue(tmp_path / "c.db")
    catalogue.db.execute("PRAGMA user_version = 99")
    catalogue.close()
    with pytest.raises(RuntimeError, match="newer"):
        Catalogue(tmp_path / "c.db")
