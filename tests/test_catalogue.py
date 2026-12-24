"""Storing results, joining them into signals, and grouping the unknown ones."""

from __future__ import annotations

import itertools
from dataclasses import replace
from pathlib import Path

import pytest

from airsweeper import merge
from airsweeper.catalogue import Analysis, Catalogue, Observed
from airsweeper.maintain import rename
from airsweeper.model import Candidate, Certainty, Evidence, Finding, Measurements, Span
from airsweeper.naming import Named, name
from airsweeper.sigmf import Meta
from airsweeper.taxonomy import load

M = Certainty.MEASURED
LIKELY = Certainty.LIKELY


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


def visit(hz: int, *evidence: tuple[str, Certainty]) -> Observed:
    """One visit with this evidence, named as the program names it."""
    said = [Evidence(kind, certainty, 0.5) for kind, certainty in evidence]
    findings = tuple(Finding("d", 1, item) for item in said)
    named = name(said, load())
    return replace(heard(hz, None, 125_000), named=named, findings=findings)


def test_a_network_keeps_the_measured_evidence_of_its_parent(catalogue: Catalogue) -> None:
    hz = 868_100_000
    network = visit(hz, ("lora", M), ("meshcore", LIKELY))
    assert network.named.type == "meshcore"
    catalogue.store(recording(catalogue, 1), analysed(network))
    for number in (2, 3):
        guess = visit(hz, ("fsk-device", LIKELY))
        catalogue.store(recording(catalogue, number), analysed(guess))
    rows = catalogue.rows("SELECT type, certainty, visits FROM signal")
    assert [tuple(r) for r in rows] == [("meshcore", LIKELY, 3)]
    types = catalogue.rows("SELECT type, certainty, visits FROM signal_type ORDER BY type")
    assert [tuple(r) for r in types] == [("lora", M, 1), ("meshcore", LIKELY, 1)]


# The rival is always a plain FSK device. The last two columns are the name when the network was heard in one visit and
# the rival in two, and the other way round: certainty comes first, then the number of visits.
RANKING = [
    # parent, child, its certainty, rival, network once, network twice
    (M, "meshcore", LIKELY, M, "fsk-device", "meshcore"),
    (M, "meshcore", LIKELY, LIKELY, "meshcore", "meshcore"),
    (LIKELY, "meshcore", LIKELY, M, "fsk-device", "fsk-device"),
    (LIKELY, "meshcore", LIKELY, LIKELY, "fsk-device", "meshcore"),
    (M, "meshcore", M, M, "fsk-device", "meshcore"),
    (M, "meshcore", M, LIKELY, "meshcore", "meshcore"),
    (LIKELY, "meshcore", M, M, "fsk-device", "meshcore"),
    (LIKELY, "meshcore", M, LIKELY, "meshcore", "meshcore"),
    (M, "meshtastic", M, M, "fsk-device", "meshtastic"),
    (M, "meshtastic", M, LIKELY, "meshtastic", "meshtastic"),
    (LIKELY, "meshtastic", M, M, "fsk-device", "meshtastic"),
    (LIKELY, "meshtastic", M, LIKELY, "meshtastic", "meshtastic"),
]


@pytest.mark.parametrize("network_visits", [1, 2])
@pytest.mark.parametrize(("parent", "child", "certainty", "rival", "once", "twice"), RANKING)
def test_a_network_ranks_as_its_parent_does(
    catalogue: Catalogue,
    parent: Certainty,
    child: str,
    certainty: Certainty,
    rival: Certainty,
    once: str,
    twice: str,
    network_visits: int,
) -> None:
    hz = 868_100_000
    network = visit(hz, ("lora", parent), (child, certainty))
    assert network.named.type == child
    visits = [network] * network_visits + [visit(hz, ("fsk-device", rival))] * (3 - network_visits)
    for number, item in enumerate(visits):
        catalogue.store(recording(catalogue, number), analysed(item))
    shown = "SELECT id, type, certainty FROM signal"
    now = [tuple(r) for r in catalogue.rows(shown)]
    expected = once if network_visits == 1 else twice
    assert now == [(1, expected, rival if expected == "fsk-device" else certainty)]
    # a catalogue that still holds the answer of an older rule comes to the same one
    with catalogue.db:
        catalogue.db.execute("UPDATE signal SET type = 'ook-device', certainty = 1")
        catalogue.db.execute("DELETE FROM signal_type")
        merge.recompute(catalogue.db)
    assert [tuple(r) for r in catalogue.rows(shown)] == now


def test_visits_of_a_parent_and_of_its_network_count_together(catalogue: Catalogue) -> None:
    hz = 868_100_000
    plain, rival = visit(hz, ("lora", M)), visit(hz, ("fsk-device", M))
    network = visit(hz, ("lora", M), ("lorawan", LIKELY))
    for number, item in enumerate((plain, network, network, rival, rival)):
        catalogue.store(recording(catalogue, number), analysed(item))
    types = catalogue.rows("SELECT type, visits FROM signal_type ORDER BY type")
    assert [r["type"] for r in catalogue.rows("SELECT type FROM signal")] == ["lorawan"]
    assert [tuple(r) for r in types] == [("fsk-device", 2), ("lora", 3), ("lorawan", 2)]


def test_a_network_shows_the_dispute_over_its_parent(catalogue: Catalogue) -> None:
    hz = 868_100_000
    disputed = replace(visit(hz, ("lora", M)), named=Named("lora", M, disputed=True))
    catalogue.store(recording(catalogue, 1), analysed(disputed))
    catalogue.store(recording(catalogue, 2), analysed(visit(hz, ("lora", M), ("lorawan", LIKELY))))
    rows = catalogue.rows("SELECT type, disputed FROM signal")
    assert [tuple(r) for r in rows] == [("lorawan", 1)]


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


def test_an_older_catalogue_is_brought_up_to_date(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    old = Catalogue(path)
    old.store(recording(old, 1), analysed(heard(446_006_250, "nfm-voice")))
    # as version 1 left it
    old.db.execute("ALTER TABLE observation DROP COLUMN found")
    old.db.execute("ALTER TABLE observation DROP COLUMN basis")
    old.db.execute("ALTER TABLE signal DROP COLUMN suspect")
    old.db.execute("PRAGMA user_version=1")
    old.close()
    for _ in range(2):  # the second time there is nothing left to do
        new = Catalogue(path)
        row = new.rows("SELECT type, found, basis FROM observation")[0]
        assert tuple(row) == ("nfm-voice", None, None)
        assert rename(new, "generic") == 1  # which can be known without the samples
        assert tuple(new.rows("SELECT found, basis FROM observation")[0]) == (None, "shape")
        new.db.execute("UPDATE observation SET basis = NULL")
        new.close()


def test_a_newer_catalogue_is_refused(tmp_path: Path) -> None:
    catalogue = Catalogue(tmp_path / "c.db")
    catalogue.db.execute("PRAGMA user_version = 99")
    catalogue.close()
    with pytest.raises(RuntimeError, match="newer"):
        Catalogue(tmp_path / "c.db")


def test_mains_pulses_keep_a_separate_row_from_the_radio(catalogue: Catalogue) -> None:
    hz = 150_143_000
    for visit in (1, 2):
        catalogue.store(
            recording(catalogue, visit),
            analysed(heard(hz, "mains-pulses", teeth=(hz,)), heard(hz, "dmr")),
        )
    rows = catalogue.rows("SELECT type, visits FROM signal ORDER BY type")
    assert [tuple(r) for r in rows] == [("dmr", 2), ("mains-pulses", 2)]
