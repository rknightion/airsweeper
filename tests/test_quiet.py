"""Quiet slices say what could be missed there, and leaks and harmonics are seen by comparing slices."""

from __future__ import annotations

import json
import weakref
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest
from numpy.lib.npyio import NpzFile

from airsweeper import quiet
from airsweeper.analyse import Analyser
from airsweeper.catalogue import Catalogue
from airsweeper.cli import main
from airsweeper.config import Config, Storage
from airsweeper.receiver import Seen, Suspect, Tuned, harmonics, mark, offsets
from airsweeper.storage import Folder, survey_path
from airsweeper.survey import Survey, make_survey
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement
from tests.helpers import record, tone
from tests.test_catalogue import analysed, heard, recording

CONFIG = Config(storage=Storage(reserve_gb=0.001))
STEP = 1_990_000
LEAK_HZ = 312_300
CLOCK_HZ = 24_576_000


def _analyse(folder: Folder) -> None:
    analyser = Analyser(folder, CONFIG)
    analyser.run(once=True)
    analyser.close()


def test_the_average_shows_what_no_recording_does(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = Folder(tmp_path)
    folder.make()
    for n in range(8):
        placed = [Placement(tone(), 433_300_000, -8.0)]
        record(folder.recordings, placed, 3.0, n, name=f"visit{n}")[1].close()
    record(folder.recordings, [], 3.0, 50, centre_hz=436_000_000, name="noise")[1].close()
    _analyse(folder)
    catalogue = Catalogue(folder.catalogue, readonly=True)
    faint, noise = quiet.slices(folder, catalogue)
    (row,) = catalogue.rows("SELECT id FROM recording WHERE name = 'noise'")
    (alone,) = quiet.slices(folder, catalogue, recording=row["id"])
    catalogue.close()
    assert (faint.recordings, faint.heard, len(faint.faint)) == (8, 0, 1)
    assert faint.faint[0].low_hz <= 433_300_000 <= faint.faint[0].high_hz
    assert (noise.recordings, noise.heard, noise.faint) == (1, 0, ())
    assert alone == noise
    # eight times the time makes steady signals 4.5 dB weaker visible, but single bursts no weaker
    assert noise.steady_db - faint.steady_db == pytest.approx(4.5, abs=1.5)
    assert noise.burst_db == pytest.approx(faint.burst_db, abs=0.1)
    assert noise.verdict().startswith("nothing found above these levels: ")
    assert main(["quiet", "--data", str(tmp_path)]) == 0
    said = capsys.readouterr().out
    assert "only in the average: 433." in said
    assert "nothing found above these levels" in said
    assert "empty" not in said


@pytest.mark.parametrize("kind", ["carrier", "steady"])
def test_a_steady_signal_at_the_limit_is_found(tmp_path: Path, kind: str) -> None:
    def average(placed: list[Placement], seed: int) -> quiet.Average:
        with record(tmp_path, placed, seed=seed)[1] as reader:
            return quiet.Average(make_survey(reader))

    limits = dict(zip(("carrier", "steady"), quiet.measure(average([], 1), [])[1:], strict=True))
    generator = tone() if kind == "carrier" else generators()["nfm-voice"]
    # both limits are for the noise of a bin or of 12.5 kHz, a placement is for its own width
    wide = {"carrier": 1220, "steady": 12_500}[kind]
    level = limits[kind] + 10 * np.log10(wide / generator.width_hz)
    found = []
    for step_db in (0.0, -8.0):
        placed = [Placement(generator, 433_300_000, float(level) + step_db)]
        lines, *_ = quiet.measure(average(placed, 2), [])
        found.append(any(x.low_hz - 5_000 < 433_300_000 < x.high_hz + 5_000 for x in lines))
    assert found == [True, False]


def test_quiet_slices_skip_waterfall_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = Folder(tmp_path)
    folder.make()
    with closing(Catalogue(folder.catalogue)) as catalogue:
        for n in range(2):
            meta, reader = record(folder.recordings, [], 0.5, n, name=f"visit{n}")
            with reader:
                make_survey(reader, burst_map=False).save(survey_path(folder.root, meta.name))
            catalogue.store(catalogue.add_recording(meta, 0), analysed())

        load = Survey.load

        def full(path: Path, **_: bool) -> Survey:
            survey = load(path)
            assert survey.waterfall_db.size > 0
            return survey

        with monkeypatch.context() as control:
            control.setattr(Survey, "load", full)
            (expected,) = quiet.slices(folder, catalogue)
        assert expected.recordings == 2

        read = NpzFile.__getitem__

        def watched(archive: NpzFile, member: str) -> np.ndarray:
            assert member.removesuffix(".npy") != "waterfall", (
                "quiet slices read the waterfall archive entry"
            )
            return read(archive, member)

        monkeypatch.setattr(NpzFile, "__getitem__", watched)
        (actual,) = quiet.slices(folder, catalogue)
        assert actual == expected


def test_only_one_recording_at_a_time_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = Folder(tmp_path)
    folder.make()
    for n in range(5):
        record(folder.recordings, [], 0.5, n, name=f"visit{n}")[1].close()
    _analyse(folder)
    waterfalls: list[weakref.ref[np.ndarray]] = []
    most = 0
    load = Survey.load

    def watched(path: Path, *, include_waterfall: bool = True) -> Survey:
        nonlocal most
        made = load(path, include_waterfall=include_waterfall)
        assert made.waterfall_db.shape == (0, 0)
        waterfalls.append(weakref.ref(made.waterfall_db))
        most = max(most, sum(w() is not None for w in waterfalls))
        return made

    monkeypatch.setattr(Survey, "load", watched)
    catalogue = Catalogue(folder.catalogue, readonly=True)
    (one,) = quiet.slices(folder, catalogue)
    catalogue.close()
    assert (one.recordings, len(waterfalls)) == (5, 5)
    assert most <= 2  # the last one, until the next has been read


def test_a_leak_and_a_clock_are_told_from_signals(tmp_path: Path) -> None:
    folder = Folder(tmp_path)
    folder.make()
    centres = [round(n * CLOCK_HZ / STEP) * STEP for n in range(5, 13)]
    real = {centres[1] - 400_000, centres[4] + 611_000}
    for n, centre in enumerate(centres):
        placed = [Placement(tone(), centre + LEAK_HZ, 15.0)]
        placed += [Placement(tone(), (n + 5) * CLOCK_HZ, 15.0)]
        placed += [Placement(tone(), hz, 15.0) for hz in real if abs(hz - centre) < 900_000]
        record(folder.recordings, placed, 2.0, n, centre, name=f"slice{n}")[1].close()
    _analyse(folder)
    catalogue = Catalogue(folder.catalogue, readonly=True)
    rows = catalogue.rows("SELECT centre_hz, suspect FROM signal")
    catalogue.close()

    def kind(hz: int) -> str | None:
        (row,) = [r for r in rows if abs(r["centre_hz"] - hz) < 3_000]
        return Suspect(**json.loads(row["suspect"])).kind if row["suspect"] else None

    assert {kind(centre + LEAK_HZ) for centre in centres} == {"offset"}
    assert {kind(n * CLOCK_HZ) for n in range(5, 13)} == {"harmonic"}
    assert {kind(hz) for hz in real} == {None}


def test_a_signal_confirmed_once_is_not_doubted_for_its_weaker_visits(tmp_path: Path) -> None:
    catalogue = Catalogue(tmp_path / "catalogue.db")
    centres = [430_000_000 + n * STEP for n in range(8)]
    for n, centre in enumerate(centres):
        catalogue.store(recording(catalogue, n, centre), analysed(heard(centre + LEAK_HZ)))
    marked = "SELECT centre_hz FROM signal WHERE suspect IS NOT NULL ORDER BY centre_hz"
    assert mark(catalogue) == 8
    # the first of them is heard again, and now well enough to measure what it is
    voice = heard(centres[0] + LEAK_HZ, "nfm-voice")
    catalogue.store(recording(catalogue, 20, centres[0]), analysed(voice))
    assert mark(catalogue) == 7
    assert [r["centre_hz"] for r in catalogue.rows(marked)] == [c + LEAK_HZ for c in centres[1:]]
    catalogue.close()


def test_many_visits_to_one_signal_do_not_hide_the_lines_of_a_clock() -> None:
    slices = []
    for n in range(5, 13):
        centre = round(n * CLOCK_HZ / STEP) * STEP
        slices.append(Tuned(centre, 1_960_000, (Seen(n, n * CLOCK_HZ, 1_200, 1.0, 10.0),)))
    often = tuple(Seen(99, slices[0].centre_hz - 404_000, 1_200, 1.0, 30.0) for _ in range(1_200))
    slices[0] = Tuned(slices[0].centre_hz, 1_960_000, slices[0].seen + often)
    assert set(harmonics(slices, {})) == set(range(5, 13))


@pytest.mark.parametrize("raster", [12_500, 25_000, 100_000])
def test_channels_on_a_raster_are_not_taken_for_leaks(raster: int) -> None:
    for seed in range(5):
        rng = np.random.default_rng(seed)
        slices = []
        for centre in range(400_000_000, 480_000_000, 2_000_000):
            count = int(rng.poisson(rng.choice([0, 3, 30])))
            hz = np.rint((centre + rng.uniform(-9e5, 9e5, count)) / raster) * raster
            seen = tuple(Seen(centre + k, int(f), 3_600, 1.0, 15.0) for k, f in enumerate(hz))
            slices.append(Tuned(centre, 1_960_000, seen))
        assert not offsets(slices)
        assert not harmonics(slices, {})
