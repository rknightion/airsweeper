"""Survey, candidates and channels, on recordings made here."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from airsweeper import candidates as finding
from airsweeper.channel import Channeliser
from airsweeper.model import Candidate, Span
from airsweeper.sigmf import Reader
from airsweeper.survey import Survey, make_survey
from airsweeper.synth import generators
from airsweeper.synth.base import Generator, fm
from airsweeper.synth.scene import Placement, drift, mix, slope, write_scene
from tests.helpers import CENTRE, RATE, record, tone


def test_floor_is_close_to_the_true_noise(tmp_path: Path) -> None:
    _, reader = record(tmp_path, [], seconds=2.0)
    survey = make_survey(reader)
    # the scene has a 1 dB tilt, so compare the density in the middle with what was made
    made = 0.01**2 / RATE
    measured = survey.noise_density(CENTRE - 100_000, CENTRE + 100_000)
    assert abs(10 * np.log10(measured / made)) < 1.2


def test_noise_gives_no_candidates(tmp_path: Path) -> None:
    total = 0
    for seed in range(8):
        _, reader = record(tmp_path, [], seconds=2.0, seed=seed)
        total += len(finding.find(make_survey(reader)))
    assert total <= 8


def test_two_carriers_stay_two(tmp_path: Path) -> None:
    placed = [Placement(tone(), CENTRE + 200_000 + n * 25_000, 25.0) for n in (0, 1)]
    _, reader = record(tmp_path, placed)
    found = finding.find(make_survey(reader))
    assert [round(c.centre_hz, -3) for c in found] == [CENTRE + 200_000, CENTRE + 225_000]
    assert all(c.duty > 0.95 for c in found)


def test_short_burst_is_found_with_its_time(tmp_path: Path) -> None:
    placed = [Placement(tone(5000, burst_s=0.005), CENTRE - 300_000, 15.0, start_s=1.5)]
    _, reader = record(tmp_path, placed)
    found = finding.find(make_survey(reader))
    assert len(found) == 1
    assert abs(found[0].centre_hz - (CENTRE - 300_000)) < 5000
    assert abs(found[0].spans[0].start - 1.5) < 0.01
    assert found[0].on_air_s < 0.05


def test_wide_signal_does_not_raise_its_own_floor(tmp_path: Path) -> None:
    def make(rng: np.random.Generator, seconds: float) -> np.ndarray:
        count = round(seconds * 1_000_000)
        return (rng.standard_normal((count, 2)) @ np.array([1, 1j]) / 2**0.5).astype(np.complex64)

    from airsweeper.synth.base import Generator

    noise = Generator("noise", 1_000_000, 1_000_000, (0, 0), make)
    _, reader = record(tmp_path, [Placement(noise, CENTRE, 15.0)])
    found = finding.find(make_survey(reader))
    assert max(c.width_hz for c in found) == pytest.approx(1_000_000, rel=0.1)


def _found(folder: Path, iq: np.ndarray) -> list[Candidate]:
    meta = write_scene(folder, "scene", iq, CENTRE, RATE)
    with Reader(folder, meta) as reader:
        return finding.find(make_survey(reader))


def test_narrow_signals_on_a_sloping_floor_stay_apart(tmp_path: Path) -> None:
    voice = generators()["nfm-voice"]
    places = [CENTRE - 808_000 + n * 147_000 for n in range(12)]
    placed = [Placement(voice, hz, 12.0) for hz in places]
    iq = mix(placed, CENTRE, RATE, 3.0, np.random.default_rng(1), tilt_db=0)
    found = _found(tmp_path, slope(iq, 12.0))
    assert [min(places, key=lambda hz: abs(hz - c.centre_hz)) for c in found] == places
    assert all(c.width_hz < 25_000 for c in found)


def test_weak_burst_is_found_with_its_time(tmp_path: Path) -> None:
    # 50 ms at the level of the noise in its own width: no single cell of the burst map stands out
    hits = 0
    for seed in range(8):
        steps = np.random.default_rng(seed + 100).choice([-1.0, 1.0], 1200)

        def make(rng: np.random.Generator, seconds: float, steps: np.ndarray = steps) -> np.ndarray:
            return fm(np.repeat(steps, 4)[: round(seconds * 96_000)] * 6_000, 96_000)

        burst = Generator("burst", 96_000, 25_000, (0, 0), make)
        placed = [Placement(burst, CENTRE + 250_000, 1.0, start_s=2.0, seconds=0.05)]
        _, reader = record(tmp_path, placed, seconds=5.0, seed=seed)
        with reader:
            found = finding.find(make_survey(reader))
        hits += any(
            abs(c.centre_hz - CENTRE - 250_000) < 10_000
            and abs(c.spans[0].start - 2.0) < 0.03
            and c.on_air_s < 0.15
            and c.origin == "scan"
            for c in found
        )
    assert hits >= 6


def test_drifting_gain_makes_no_candidates(tmp_path: Path) -> None:
    total = 0
    for seed in range(4):
        iq = mix([], CENTRE, RATE, 10.0, np.random.default_rng(seed))
        total += len(_found(tmp_path, drift(iq, RATE, 1.0)))
    assert total <= 1


def _candidate(low: int, high: int, seconds: float) -> Candidate:
    whole = (Span(0.0, seconds),)
    return Candidate(0, low, high, (low + high) // 2, 20.0, -40.0, 1.0, whole)


@pytest.mark.parametrize("rate", [2_400_000, 3_000_000, 3_200_000, 6_000_000, 10_000_000])
def test_channel_block_count_is_fft_friendly(tmp_path: Path, rate: int) -> None:
    _, reader = record(tmp_path, [], seconds=0.5, rate_hz=rate)
    with reader:
        count = Channeliser(reader, make_survey(reader, burst_map=False)).count
    assert count >= 20 and count % 20 == 0
    remaining = count
    for prime in (2, 3, 5, 7, 11):
        while remaining % prime == 0:
            remaining //= prime
    assert remaining == 1, f"FFT block count {count} has a prime factor above 11"


@pytest.mark.parametrize("rate", [2_400_000, 3_000_000, 10_000_000])
def test_channel_keeps_phase_across_blocks(tmp_path: Path, rate: int) -> None:
    seconds = 1.0
    _, reader = record(
        tmp_path, [Placement(tone(), CENTRE + 401_000, 40.0)], seconds=seconds, rate_hz=rate
    )
    survey = make_survey(reader)
    wanted = _candidate(CENTRE + 396_000, CENTRE + 406_000, seconds)
    channel = next(iter(Channeliser(reader, survey).run([wanted])))
    assert channel.rate_hz == 25_000
    assert channel.iq.size == round(channel.rate_hz * seconds)
    phase = np.unwrap(np.angle(channel.iq[200:-200]))
    slope, start = np.polyfit(np.arange(phase.size), phase, 1)
    assert np.std(phase - slope * np.arange(phase.size) - start) < 0.1
    assert slope * channel.rate_hz / (2 * np.pi) == pytest.approx(
        CENTRE + 401_000 - channel.centre_hz, abs=2
    )


def test_channel_level_and_noise_match(tmp_path: Path) -> None:
    _, reader = record(tmp_path, [Placement(tone(10_000), CENTRE + 401_000, 20.0)], seconds=2.0)
    survey = make_survey(reader)
    wanted = _candidate(CENTRE + 396_000, CENTRE + 406_000, 2.0)
    empty = _candidate(CENTRE - 406_000, CENTRE - 396_000, 2.0)
    signal, noise = Channeliser(reader, survey).run([wanted, empty])
    assert 10 * np.log10(np.mean(noise.envelope**2) / noise.noise_power) == pytest.approx(
        0, abs=0.6
    )
    # 20 dB in 10 kHz, seen through a 14 kHz channel
    assert 10 * np.log10(signal.snr) == pytest.approx(18.5, abs=1.0)


def test_survey_survives_a_round_trip(tmp_path: Path) -> None:
    _, reader = record(tmp_path, [], seconds=1.0)
    survey = make_survey(reader)
    survey.save(tmp_path / "s.npz")
    again = Survey.load(tmp_path / "s.npz")
    assert again.bursts is None
    assert np.array_equal(again.floor_db, survey.floor_db)
    assert np.abs(again.waterfall_db - survey.waterfall_db).max() < 0.5


def _piece(id_: int, low_hz: int, width_hz: int, snr_db: float) -> Candidate:
    spans = tuple(Span(t, t + 0.007) for t in (0.05, 0.38, 0.83))
    middle = low_hz + width_hz // 2
    return Candidate(id_, low_hz, low_hz + width_hz, middle, snr_db, snr_db - 80, 0.02, spans)


@pytest.mark.parametrize(("wide_db", "hidden"), [(20.0, set()), (-1.0, {0})])
def test_a_signal_is_no_piece_of_its_own_tone(wide_db: float, hidden: set[int]) -> None:
    # the search often splits the upper tone of a two-tone signal off; a splash is far weaker than its burst
    wide = _piece(0, 868_897_000, 94_000, wide_db)
    upper = _piece(1, 868_993_500, 9_000, 24.0)
    assert finding.companions([wide, upper], 0.0017) == hidden


@pytest.mark.parametrize("samples", [0, 1, 40, 2000])
def test_no_names_on_short_unmodulated_channels(samples: int) -> None:
    from airsweeper.channel import Channel
    from airsweeper.detectors.base import Context
    from airsweeper.detectors.fourfsk import DigitalVoice
    from airsweeper.detectors.paging import Flex, Pocsag
    from airsweeper.detectors.srd import ShortRange

    rate = 50_000
    seconds = samples / rate
    spans = (Span(0, seconds),)
    c = Candidate(0, -5000, 5000, 0, 20, -30, 1, spans)
    channel = Channel(c, rate, fm(np.zeros(samples), rate), spans, 0.0001)
    for detector in (Pocsag(), Flex(), DigitalVoice(), ShortRange()):
        assert not list(detector.examine(channel, Context(0, rate, seconds)))


def test_unequal_tones_need_repeated_coincident_bursts() -> None:
    from dataclasses import replace

    a = _piece(0, 100000000, 20000, 22)
    b = _piece(1, a.high_hz + 3000, 41000, 21)
    assert len(finding._join_tones([a, b])) == 1
    shifted = tuple(Span(t.start + 0.003, t.stop + 0.003) for t in b.spans)
    for other in (
        replace(b, spans=shifted),
        replace(b, peak_db=b.peak_db - 5),
        replace(b, spans=b.spans[:1]),
    ):
        assert finding._join_tones([a, other]) == [a, other]
    single = [replace(c, spans=c.spans[:1]) for c in (a, b)]
    assert finding._join_tones(single) == single
