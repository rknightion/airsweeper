"""The register that is shipped holds nothing about people, and a lookup only suggests."""

from __future__ import annotations

import csv
from compression import zstd
from datetime import date
from pathlib import Path

import pytest

from airsweeper import packs, reference
from airsweeper.config import Location

HEAD = (
    "Frequency (Hz),Station Type,Channel Width (Hz),Antenna ERP,Antenna ERP Unit,Antenna ERP Type,Antenna Height,"
    "Emission Code,Licencee Surname,Licencee First Name,Licencee Company,Product Description,Latitude(Deg),"
    "Longitude(Deg),Licence Number,NGR"
)
ROWS = """\
453000000,T,12500,25,W,E,10,11K0F3E,-,-,Example Taxis Ltd,Business Radio,51.123456,-1.987654,X1,ZZ1
453000000,R,12500,-,-,-,10,11K0F3E,-,-,Example Taxis Ltd,Business Radio,51.123456,-1.987654,X1,ZZ1
453000000,T,12500,14,dBW,E,10,7K60FXE,-,-,Example Council,Business Radio,55.0,-3.0,X2,ZZ2
453000000,T,12500,25,W,E,10,11K0F3E,Surname,First,Example Farm Ltd,Business Radio,52.0,-1.0,X3,ZZ3
453000000,T,12500,25,W,E,10,11K0F3E,-,-,A N Other,Business Radio,52.0,-1.0,X4,ZZ4
453000000,T,12500,25,W,E,10,11K0F3E,-,-,Mr A N Other t/a Example Ltd,Business Radio,52.0,-1.0,X5,ZZ5
9000000000,T,12500,25,W,E,10,11K0F3E,-,-,Example Links Ltd,Fixed Links,52.0,-1.0,X6,ZZ6
"""


@pytest.fixture
def small(tmp_path: Path) -> reference.Register:
    source = tmp_path / "in.csv"
    source.write_text(f"{HEAD}\n{ROWS}", "utf-8")
    assert reference.build(source, tmp_path / "out.zst", date(2026, 1, 2)) == 3
    return reference.Register((tmp_path / "out.zst").read_bytes())


def test_only_organisations_keep_a_name_and_a_place(small: reference.Register) -> None:
    assert small.dated == "2026-01-02"
    rows = [dict(zip(reference.COLUMNS, row, strict=True)) for row in csv.reader(small.lines)]
    assert [(r["organisation"], r["lat"], r["lon"], r["erp_dbw"]) for r in rows] == [
        ("", "", "", "14"),
        ("Example Taxis Ltd", "51.12", "-1.99", "14"),
        ("Example Council", "55.00", "-3.00", "14"),
    ]
    text = "\n".join(small.lines)
    for private in ("Surname", "Other", "Farm", "X1", "ZZ", "51.123"):
        assert private not in text


@pytest.mark.parametrize(
    ("type_id", "location", "first"),
    [
        ("nfm-voice", None, "Example Taxis Ltd"),
        ("dmr", None, "Example Council"),
        (None, Location(55.0, -3.1), "Example Council"),
        (None, Location(51.0, -2.0), "Example Taxis Ltd"),
    ],
)
def test_the_likeliest_user_comes_first(
    small: reference.Register, type_id: str | None, location: Location | None, first: str
) -> None:
    found = small.possible_users(453_001_000, type_id, location)
    assert found[0].name == first
    assert found[-1].name == ""
    assert (found[0].km is None) == (location is None)
    assert small.possible_users(453_012_500, type_id, location) == []


def test_a_changed_layout_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "in.csv").write_text("a,b\n1,2\n", "utf-8")
    with pytest.raises(reference.RegisterError, match="layout"):
        reference.build(tmp_path / "in.csv", tmp_path / "out", date(2026, 1, 2))
    assert not (tmp_path / "out").exists()


def test_a_failed_fetch_leaves_the_old_copy(tmp_path: Path) -> None:
    (tmp_path / reference.NAME).write_bytes(b"old")
    with pytest.raises(reference.RegisterError, match="fetched"):
        reference.fetch(tmp_path, (tmp_path / "missing.csv").as_uri())
    assert [p.name for p in tmp_path.iterdir()] == [reference.NAME]
    assert (tmp_path / reference.NAME).read_bytes() == b"old"


def test_the_shipped_register_holds_no_people() -> None:
    packed = (packs.root("uk") / reference.NAME).read_bytes()
    lines = zstd.decompress(packed).decode().splitlines()
    assert lines[1].split(",") == list(reference.COLUMNS)
    rows = list(csv.reader(lines[2:]))
    assert len(rows) > 50_000
    for row in rows:
        name, places = row[9], row[7:9]
        if name:
            assert reference.is_organisation(name)
        else:
            assert places == ["", ""]
        assert all(len(place.partition(".")[2]) <= 2 for place in places)


@pytest.mark.parametrize(
    ("hz", "name"),
    [
        (446_006_250, "PMR446 channel 1"),
        (156_800_000, "Marine channel 16 (calling and distress)"),
        (161_975_000, "AIS 1"),
        (225_648_000, "DAB block 12B"),
        (150_000_000, None),
    ],
)
def test_channels(hz: int, name: str | None) -> None:
    assert packs.channel("uk", hz) == name


def test_allocations() -> None:
    assert reference.allocations("uk", 145_000_000) == ["AMATEUR", "AMATEUR-SATELLITE"]
    assert reference.allocations("generic", 145_000_000) == []
