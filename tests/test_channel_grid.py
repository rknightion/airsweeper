"""Tuning and band-plan names do not depend on the FFT block length."""

from pathlib import Path

import numpy as np
import pytest
from scipy import fft

from airsweeper.channel import Channeliser
from airsweeper.examine import Examiner
from airsweeper.model import Candidate, Certainty, Span
from airsweeper.naming import Named
from airsweeper.packs import Band, BandPlan
from airsweeper.sigmf import Reader
from airsweeper.survey import make_survey
from airsweeper.synth.base import Generator, fm, unit
from airsweeper.synth.scene import Placement, mix, write_scene
from airsweeper.taxonomy import SignalType, Taxonomy
from tests.helpers import record, tone


@pytest.mark.parametrize(
    ("type_id", "waveform", "amounts", "named"),
    [
        (
            "nfm-voice",
            "constant_envelope",
            (0.332, 0.3222, 0.332, 0.320, 0.320, 0.3138, 0.332),
            {0, 1, 2, 6},
        ),
        ("ssb-voice", "noise_like", (0.1607, 0.171, 0.172, 0.1803, 0.168, 0.1836, 0.170), {0}),
    ],
)
def test_fft_grid_keeps_bandplan_names(
    tmp_path: Path, type_id: str, waveform: str, amounts: tuple[float, ...], named: set[int]
) -> None:
    # These two synthetic scenes straddle the waveform cut-offs. A name on one
    # side and only a hint on the other both have to survive the FFT change.
    rate, centre, seconds = 2_400_000, 431_000_127, 1.28
    carriers = [430_625_000 + i * 125_000 + i - 2 for i in range(7)]
    gen_rate = 50_000
    is_pm = type_id == "nfm-voice"
    width, snr = (6000, 19) if is_pm else (3500, 28)

    def generator(amount: float) -> Generator:
        def make(rng: np.random.Generator, duration: float) -> np.ndarray:
            count = round(duration * gen_rate)
            t = np.arange(count) / gen_rate
            hum = np.cos(2 * np.pi * 57 * t)
            if is_pm:
                return fm(57 * 0.46 * hum + 2500 * amount * np.cos(2 * np.pi * 2500 * t), gen_rate)
            # Stationary band-limited noise and the 57 Hz hum, not speech.
            f = np.abs(fft.fftfreq(count, 1 / gen_rate))
            raw = rng.standard_normal(count) + 1j * rng.standard_normal(count)
            band = fft.ifft(fft.fft(raw) * ((f >= 450) & (f <= 1275)))
            return unit(np.sqrt(amount) * (1 + 0.8 * hum) + np.sqrt(1 - amount) * unit(band))

        return Generator("boundary", gen_rate, width, (0, 0), make)

    placed = [Placement(generator(a), hz, snr) for a, hz in zip(amounts, carriers, strict=True)]
    iq = mix(placed, centre, rate, seconds, np.random.default_rng(17), tilt_db=0)
    meta = write_scene(tmp_path, "boundary", iq, centre, rate, format_="cf32_le")
    band = Band(centre - 500_000, centre + 500_000, "fixture", (type_id,), 125_000)
    spec = SignalType(
        type_id,
        "fixture",
        "fixture",
        "signal",
        "test-owned band-plan suggestion",
        widths_hz=(1000, 9000),
        waveform=frozenset({waveform}),
    )
    taxonomy = Taxonomy({type_id: spec}, {})
    with Reader(tmp_path, meta) as reader:
        result = Examiner(
            reader,
            plan=BandPlan("fixture", (band,)),
            taxonomy=taxonomy,
            only=("am-voice", "ssb-voice", "nfm-voice", "carrier"),
        ).run()

    assert not result.errors and not result.not_examined
    rows = sorted(result.observations, key=lambda row: row.candidate.centre_hz)
    for i, (row, hz) in enumerate(zip(rows, carriers, strict=True)):
        assert abs(row.candidate.centre_hz - hz) < 1500
        assert not row.findings
        expected = (
            Named(type_id, Certainty.LIKELY, basis="band-plan")
            if i in named
            else Named(None, Certainty.UNKNOWN, hint=type_id)
        )
        assert row.named == expected, (
            f"FFT grid changed the {type_id} band-plan result for signal {i}"
        )


@pytest.mark.parametrize(
    ("rate", "offset", "tuned"),
    [(2_400_000, 401_000, 401000.47984645), (3_200_000, -401_000, -400998.71959027)],
)
def test_fft_grid_preserves_tune_and_phase(
    tmp_path: Path, rate: int, offset: int, tuned: float
) -> None:
    centre, seconds = 431_000_000, 1.03
    hz = centre + offset
    _, reader = record(
        tmp_path, [Placement(tone(), hz, 55)], seconds=seconds, centre_hz=centre, rate_hz=rate
    )
    wanted = Candidate(0, hz - 1500, hz + 1500, hz, 50, -40, 1, (Span(0, seconds),))
    with reader:
        bank = Channeliser(reader, make_survey(reader, burst_map=False))
        (channel,) = bank.run([wanted])

    assert channel.centre_hz - centre == pytest.approx(tuned, abs=1e-6)
    assert channel.iq.size == round(seconds * channel.rate_hz)
    # Remove the expected carrier phase. One constant remains, including on
    # both sides of each overlap-save boundary and after the partial last block.
    part = channel.iq[200:-200]
    turn = 2 * np.pi * (offset - tuned) / channel.rate_hz * np.arange(part.size)
    flat = part * np.exp(-1j * turn)
    error = np.angle(flat * np.conj(flat.mean()))
    assert np.max(np.abs(error)) < 0.03
