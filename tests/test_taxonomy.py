"""The type lists, the detectors, the generators and the country packs must agree."""

from __future__ import annotations

import pytest

from airsweeper import packs
from airsweeper.detectors import detectors
from airsweeper.synth import generators
from airsweeper.taxonomy import load


def test_parents_make_no_loops() -> None:
    taxonomy = load()
    for type_id in taxonomy:
        assert type_id not in taxonomy.ancestors(type_id)


def test_detectors_and_types_match() -> None:
    taxonomy = load()
    reported = {type_id for detector in detectors() for type_id in detector.types}
    assert reported <= set(taxonomy), "a detector reports a type that is not listed"
    listed = {t for t, item in taxonomy.items() if item.recognition == "detector"}
    parents = {parent for type_id in reported for parent in taxonomy.ancestors(type_id)}
    assert listed <= reported | parents, "listed as recognised, but no detector reports it"
    assert all(item.reason for item in taxonomy.values() if item.recognition == "none")


def test_every_recognised_type_says_what_its_name_rests_on() -> None:
    taxonomy = load()
    assert [t for d in detectors() for t in d.types if not taxonomy[t].told_by] == []


def test_generators_make_listed_types() -> None:
    assert set(generators()) <= set(load())


@pytest.mark.parametrize("country", packs.available())
def test_band_plans_use_listed_types(country: str) -> None:
    plan = packs.bandplan(country)
    for band in plan.bands:
        assert band.low_hz < band.high_hz, band.name
        assert set(band.types) <= set(load()), band.name
        assert plan.at(band.low_hz) == band
        assert plan.at(band.high_hz - 1) == band
