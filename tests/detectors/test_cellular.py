"""GSM, GSM-R, LTE and NR: named at 20 dB, and nothing else is."""

from __future__ import annotations

import numpy as np
import pytest

from airsweeper.model import Certainty
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, fm, speech, unit
from airsweeper.synth.cellular import GSM_HZ, gsm, nr
from airsweeper.synth.scene import Placement
from tests.harness import analyse, assert_named, evidence

OWN = ["gsm", "cellular"]
CENTRE = 940_000_000


def analogue(kind: str) -> Generator:
    rate = 480_000 if kind == "broadcast" else 48_000

    def make(rng: np.random.Generator, seconds: float) -> IQ:
        count = round(seconds * rate)
        if kind == "carrier":
            return np.ones(count, np.complex64)
        audio = speech(rng, count, rate)
        if kind == "am":
            return unit(1 + 0.8 * audio + 0j)
        return fm(audio * (60_000 if kind == "broadcast" else 2500), rate)

    return Generator(kind, rate, 180_000 if kind == "broadcast" else 8000, (0, 0), make)


def found_types(placements: list[Placement], seed: int = 1) -> list[str]:
    found = analyse(placements, CENTRE, 1.0, seed, detectors=OWN)
    assert not [f.error for o in found for f in o.findings if f.error]
    return [f.evidence.type for o in found for f in o.findings if f.evidence]


@pytest.mark.parametrize("type_id", ["gsm", "gsm-r", "lte", "nr"])
@pytest.mark.parametrize("seed", [1, 3])
def test_named_at_20_db(type_id: str, seed: int) -> None:
    observed = assert_named(type_id, Certainty.MEASURED, seed=seed, detectors=OWN)
    assert observed.named.type == type_id


def test_every_tone_is_followed_by_a_synchronisation_burst() -> None:
    found = evidence(assert_named("gsm", Certainty.MEASURED, detectors=OWN), "gsm")
    assert found is not None
    # five tones in each 235.4 ms, so 20 to 22 in a second
    assert 20 <= float(found.facts["tones"]) <= 22
    assert found.facts["sync_bursts"] == found.facts["tones"]


@pytest.mark.parametrize("offset", [-4000, 4000])
def test_traffic_carrier_without_tones(offset: int) -> None:
    signal = Generator("gsm", GSM_HZ, 240_000, (0, 0), lambda rng, s: gsm(rng, s, beacon=False))
    found = analyse([Placement(signal, CENTRE + offset, 20)], CENTRE, 1.0, 2, detectors=OWN)
    kept = [e for o in found if (e := evidence(o, "gsm"))]
    assert len(kept) == 1
    assert "slots" in kept[0].facts
    assert "tones" not in kept[0].facts


def test_railway_band_ends_at_925_mhz() -> None:
    signal = generators()["gsm"]
    centre = 925_000_000
    placed = [Placement(signal, centre - 400_000, 20), Placement(signal, centre + 400_000, 20)]
    found = analyse(placed, centre, 1.0, detectors=OWN)
    kept = {o.named.type: o.candidate.centre_hz for o in found if evidence(o, o.named.type or "")}
    assert kept["gsm-r"] < centre < kept["gsm"]


def test_neighbours_in_a_wide_slice_keep_their_names_and_edges() -> None:
    fast = Generator("nr", 15_360_000, 8_640_000, (0, 0), lambda rng, s: nr(rng, s, 30_000))
    types = generators()
    lte = [Placement(types["lte"], CENTRE - 1_500_000, 20)]
    found = analyse(lte, CENTRE, 1.0, 1, 10_000_000, OWN)
    kept = [o for o in found if evidence(o, "lte")]
    assert len(kept) == 1
    assert kept[0].candidate.centre_hz == pytest.approx(CENTRE - 1_500_000, abs=30_000)
    assert kept[0].candidate.width_hz == pytest.approx(4_500_000, rel=0.03)
    found = analyse([Placement(fast, CENTRE, 20)], CENTRE, 1.0, 1, 10_000_000, OWN)
    kept_nr = [e for o in found if (e := evidence(o, "nr"))]
    assert len(kept_nr) == 1
    assert kept_nr[0].facts["spacing_hz"] == 30_000


def test_without_a_synchronisation_signal_it_stays_ofdm() -> None:
    """At the edge of a carrier the prefix shows, but LTE and NR cannot be told apart."""
    lte = generators()["lte"]

    def shifted(rng: np.random.Generator, seconds: float) -> IQ:
        # moved here, not by the scene, which would fold the far side back into the slice
        iq = lte.make(rng, seconds)
        turn = np.exp(2j * np.pi * 1_800_000 / lte.rate_hz * np.arange(iq.size))
        return (iq * turn).astype(np.complex64)

    edge = Generator("lte", lte.rate_hz, lte.width_hz, (0, 0), shifted)
    assert found_types([Placement(edge, CENTRE, 20)]) == ["ofdm"]


def test_nothing_in_noise() -> None:
    assert found_types([]) == []


@pytest.mark.parametrize("kind", ["fm", "am", "carrier", "broadcast"])
def test_nothing_on_analogue_signals(kind: str) -> None:
    assert found_types([Placement(analogue(kind), CENTRE + 100_000, 40)]) == []


@pytest.mark.parametrize("type_id", ["dab", "dvb-t", "dvb-t2", "ofdm"])
def test_nothing_on_broadcast_ofdm(type_id: str) -> None:
    assert found_types([Placement(generators()[type_id], CENTRE, 20)]) == []
