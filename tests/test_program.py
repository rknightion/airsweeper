"""Recording, analysis in child processes, and recovery from crashes."""

from __future__ import annotations

import itertools
import json
import os
import signal
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from airsweeper import analyse, maintain, record, sources, storage
from airsweeper.analyse import Analyser, Busy
from airsweeper.catalogue import Catalogue
from airsweeper.cli import main
from airsweeper.config import Config, PassPlan, Radio, Storage
from airsweeper.plan import needs, parts, slices
from airsweeper.record import Recorder
from airsweeper.sigmf import Meta, Reader, export_pair, meta_path, read_meta
from airsweeper.sources.base import Capture, RadioInfo, SourceError
from airsweeper.storage import Folder, lacks_room, survey_path
from airsweeper.supervise import Supervisor
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement
from tests.helpers import record as make
from tests.test_catalogue import analysed, heard, recording

INFO = RadioInfo(
    "fake", 24_000_000, 1_766_000_000, (2_400_000,), 0.83, (0.0, 10.0, 20.0), "ci16_le"
)
RADIO = Radio("fake", "fake", gain=0.0)
PLAN = PassPlan("p", ((433.0, 436.0),), seconds=0.2, visits=2)
CONFIG = Config(storage=Storage(reserve_gb=0.001))


class Fake:
    """Gives noise. script says how many samples to leave out of each capture."""

    def __init__(self, script: tuple[int, ...] = ()) -> None:
        self.script = list(script)
        self.captures = 0

    def describe(self) -> RadioInfo:
        return INFO

    def capture(
        self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
    ) -> Capture:
        count = round(seconds * rate_hz)
        missing = self.script[self.captures] if self.captures < len(self.script) else 0
        self.captures += 1
        rng = np.random.default_rng(self.captures)
        level = 100 * 10 ** (gain / 20)
        rng.normal(0, level, 2 * (count - missing)).astype("<i2").tofile(path)
        start = datetime(2026, 1, 1, 0, self.captures // 60, self.captures % 60, tzinfo=UTC)
        return Capture(count - missing, 0, start, seconds)

    def close(self) -> None:
        pass


def recorder(folder: Folder, source: Fake, config: Config = CONFIG) -> Recorder:
    return Recorder(folder, config, RADIO, [(RADIO, INFO)], source, say=lambda _: None)


def test_two_radios_share_the_slices() -> None:
    other = replace(RADIO, label="other", low_hz=434_000_000)
    plan = PassPlan("p", ((430.0, 440.0),))
    made = slices(plan, [(RADIO, INFO), (other, INFO)])
    edges = [(s.centre_hz - s.usable_hz // 2, s.centre_hz + s.usable_hz // 2) for s in made]
    assert edges[0][0] == 430_000_000
    assert edges[-1][1] >= 440_000_000
    assert all(after[0] <= before[1] - 100_000 for before, after in itertools.pairwise(edges))
    assert {s.radio for s in made if s.centre_hz < 434_000_000} == {"fake"}
    assert {s.radio for s in made if s.centre_hz > 435_000_000} == {"fake", "other"}


def test_no_radio_is_tuned_past_its_end() -> None:
    lower = replace(RADIO, high_hz=434_000_000)
    upper = replace(RADIO, label="upper", low_hz=434_000_000)
    made = slices(PassPlan("p", ((430.0, 440.0),)), [(lower, INFO), (upper, INFO)])
    assert all(s.centre_hz <= 434_000_000 for s in made if s.radio == lower.label)
    assert all(s.centre_hz >= 434_000_000 for s in made if s.radio == "upper")
    edges = [(s.centre_hz - s.usable_hz // 2, s.centre_hz + s.usable_hz // 2) for s in made]
    assert edges[-1][1] >= 440_000_000
    assert all(after[0] <= before[1] - 100_000 for before, after in itertools.pairwise(edges))
    alone = slices(PassPlan("p", ((430.0, 440.0),)), [(lower, INFO)])
    assert max(s.centre_hz for s in alone) <= 434_000_000


def test_a_narrow_range_is_one_slice() -> None:
    assert len(slices(PassPlan("p", ((433.0, 434.99),)), [(RADIO, INFO)])) == 1


def test_a_rate_too_low_to_move_on_is_refused() -> None:
    with pytest.raises(ValueError, match="too low"):
        slices(PassPlan("p", ((24.0, 25.0),)), [(replace(RADIO, rate_hz=100_000), INFO)])


def test_a_long_stay_is_several_recordings() -> None:
    assert parts(150) == [60, 60, 30]
    assert parts(60) == [60]


def test_needs_add_up() -> None:
    total = needs([PLAN], [(RADIO, INFO)])
    assert (total.slices, total.recordings) == (2, 4)
    assert 0 < total.low_bytes < total.high_bytes


def test_a_pass_continues_where_it_stopped(tmp_path: Path) -> None:
    folder = Folder(tmp_path)
    source = Fake()
    first = recorder(folder, source)
    original = first._one

    def stop_after_one(*args: object) -> None:
        original(*args)  # ty: ignore[invalid-argument-type]
        raise KeyboardInterrupt

    first._one = stop_after_one  # ty: ignore[invalid-assignment]
    with pytest.raises(KeyboardInterrupt):
        first.run([PLAN])
    recorder(folder, source).run([PLAN])
    assert source.captures == 4
    catalogue = Catalogue(folder.catalogue)
    assert catalogue.count("ready") == 4
    assert catalogue.rows("SELECT finished FROM pass")[0]["finished"]


def test_a_short_capture_is_tried_again_and_the_best_is_kept(tmp_path: Path) -> None:
    source = Fake((100_000, 50_000, 200_000))
    recorder(Folder(tmp_path), source).run([replace(PLAN, ranges_mhz=((433.0, 434.0),), visits=1)])
    assert source.captures == 3
    metas = [read_meta(p) for p in (tmp_path / "recordings").glob("*.sigmf-meta")]
    assert [m.samples for m in metas] == [480_000 - 50_000]
    assert not list((tmp_path / "recordings").glob("*.part"))


def test_a_recording_says_where_samples_are_missing(tmp_path: Path) -> None:
    class Leaky(Fake):
        def capture(
            self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
        ) -> Capture:
            got = super().capture(centre_hz, rate_hz, seconds, gain, path)
            return replace(got, dropped=600, gaps=((1000, 500), (240_000, 100)))

    folder = Folder(tmp_path)
    plan = replace(PLAN, ranges_mhz=((433.0, 434.0),), visits=1)
    recorder(folder, Leaky()).run([plan])
    (path,) = folder.recordings.glob("*.sigmf-meta")
    meta = read_meta(path)
    assert (meta.dropped, meta.gaps) == (600, ((1000, 500), (240_000, 100)))
    # a cut from the second half holds only the second gap, at its own rate
    centre = meta.centre_hz
    made = maintain.cut(folder, meta, centre - 100_000, centre + 100_000, tmp_path / "out", 0.05)
    step = meta.rate_hz // made.rate_hz
    assert step > 1
    assert (made.dropped, made.gaps) == (100 // step, ((120_000 // step, 100 // step),))
    unplaced = replace(meta, dropped=5000)
    made = maintain.cut(folder, unplaced, centre - 100_000, centre + 100_000, tmp_path / "out")
    assert made.dropped is None


def test_only_a_recording_with_a_loss_is_tried_again(tmp_path: Path) -> None:
    class Late(Fake):
        tries = 0

        def capture(
            self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
        ) -> Capture:
            got = super().capture(centre_hz, rate_hz, seconds, gain, path)
            self.tries += 1
            # the last samples always come a second late, which is no loss
            return replace(got, elapsed=seconds + 1.0, dropped=5_000 if self.tries == 1 else 0)

    source = Late()
    plan = replace(PLAN, ranges_mhz=((433.0, 434.0),), visits=1, gain=10.0)
    recorder(Folder(tmp_path), source).run([plan])
    (path,) = Folder(tmp_path).recordings.glob("*.sigmf-meta")
    assert source.tries == 2
    assert read_meta(path).dropped == 0


def test_a_rate_that_the_radio_does_not_list_is_used() -> None:
    fast = replace(RADIO, rate_hz=10_000_000)
    assert {s.rate_hz for s in slices(PLAN, [(fast, INFO)])} == {10_000_000}


def test_only_the_lowest_gain_is_left_under_a_strong_signal(tmp_path: Path) -> None:
    class Loud(Fake):
        def capture(
            self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
        ) -> Capture:
            n = np.arange(round(seconds * rate_hz))
            wave = 25_000 * 10 ** (gain / 20) * np.exp(0.4j * n).astype(np.complex64)
            np.clip(wave.view(np.float32), -32768, 32767).astype("<i2").tofile(path)
            return Capture(n.size, 0, datetime(2026, 1, 1, tzinfo=UTC), seconds)

    item = slices(PLAN, [(RADIO, INFO)])[0]
    many = replace(INFO, gains=tuple(map(float, range(22))))
    assert record.choose_gain(Loud(), many, item, tmp_path / "iq") == 0.0


def test_gain_stops_before_clipping(tmp_path: Path) -> None:
    class Loud(Fake):
        def capture(
            self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
        ) -> Capture:
            n = np.arange(round(seconds * rate_hz))
            tone = 6000 * 10 ** (gain / 20) * np.exp(2j * np.pi * 0.1 * n)
            both = np.stack([tone.real, tone.imag], 1).ravel()
            both += np.random.default_rng(1).normal(0, 50, both.size)
            np.clip(both, -32768, 32767).astype("<i2").tofile(path)
            return Capture(n.size, 0, datetime.now(UTC), seconds)

    item = slices(PLAN, [(RADIO, INFO)])[0]
    assert record.choose_gain(Loud(), INFO, item, tmp_path / "x") < 20


def test_recording_pauses_at_the_reserve(tmp_path: Path) -> None:
    folder = Folder(tmp_path)
    folder.make()
    full = Config(storage=Storage(reserve_gb=folder.free() / 1e9 + 100))
    assert "left free" in (lacks_room(folder, full) or "")
    (folder.recordings / "a").write_bytes(b"x" * 1_000_000)
    limited = Config(storage=Storage(reserve_gb=0.001, limit_gb=0.00102))
    assert lacks_room(folder, limited) is None
    assert "limit" in (lacks_room(folder, limited, paused=True) or "")  # 5% more is needed to go on


def test_run_asks_each_radio_only_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    held: list[str] = []

    class Exclusive(Fake):
        """Like an Airspy: only one process at a time can open it."""

        def __init__(self, radio: Radio) -> None:
            super().__init__()
            if radio.label in held:
                raise SourceError("the radio is busy")
            self.label = radio.label
            held.append(self.label)

        def close(self) -> None:
            held.remove(self.label)

    monkeypatch.setenv("AIRSWEEPER_FOUND", "[]")  # put back afterwards
    monkeypatch.setattr(sources, "open_source", Exclusive)
    monkeypatch.setattr(Supervisor, "run", lambda _: 0)
    (tmp_path / "config.toml").write_text(
        "[storage]\nreserve_gb = 0.001\n"
        '[[radio]]\nlabel = "one"\ndriver = "airspy"\nhigh_hz = 434000000\n'
        '[[radio]]\nlabel = "two"\ndriver = "airspy"\nlow_hz = 434000000\n'
        '[[pass]]\nname = "p"\nranges_mhz = [[433, 435.5]]\nseconds = 0.1\n'
    )
    assert main(["run", "--data", str(tmp_path)]) == 0
    held.append("one")  # its recorder is at work
    assert main(["record", "--radio", "two", "--data", str(tmp_path)]) == 0
    names = [p.name for p in (tmp_path / "recordings").glob("*_two.sigmf-meta")]
    assert names


@pytest.fixture
def data(tmp_path: Path) -> Folder:
    """A data folder with one plain recording of a carrier."""
    folder = Folder(tmp_path)
    folder.make()
    make(folder.recordings, [Placement(generators()["carrier"], 433_200_000, 25.0)], 2.0)[1].close()
    return folder


def state(folder: Folder) -> list[tuple]:
    catalogue = Catalogue(folder.catalogue)
    rows = [tuple(r) for r in catalogue.rows("SELECT state, attempts, error FROM recording")]
    catalogue.close()
    return rows


def finish(folder: Folder) -> None:
    analyser = Analyser(folder, CONFIG)
    analyser.run(once=True)
    analyser.close()


def test_the_oldest_makes_room_for_the_next(data: Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    def never(_: float) -> None:
        raise AssertionError("it waits for room that nobody makes")

    finish(data)
    monkeypatch.setattr(record.time, "sleep", never)
    capture = 0.2 * 2_400_000 * 4
    room = Storage(reserve_gb=0.001, limit_gb=1.1 * capture / 1e9, delete_oldest=True)
    plan = replace(PLAN, ranges_mhz=((433.0, 434.0),), visits=1)
    recorder(data, Fake(), replace(CONFIG, storage=room)).run([plan])
    assert sorted(row[0] for row in state(data)) == ["ready", "removed"]


def test_analysis_compresses_and_names(data: Folder) -> None:
    finish(data)
    assert state(data) == [("done", 0, None)]
    names = {p.name for p in data.recordings.iterdir()}
    assert names == {"scene.sigmf-meta", "scene.sigmf-data.zst"}
    assert not list(data.working.iterdir())


def test_only_one_analyser_at_a_time(data: Folder) -> None:
    first = Analyser(data, CONFIG)
    assert analyse.running(data)
    with pytest.raises(Busy):
        Analyser(data, CONFIG)
    first.close()
    assert not analyse.running(data)


def test_a_job_that_was_cut_off_is_done_again(data: Folder) -> None:
    analyser = Analyser(data, CONFIG)
    analyser.catalogue.claim("ready", "preparing")
    analyser.catalogue.close()  # as if the power went: nothing is put back
    analyser._lock.close()
    (data.recordings / "scene.sigmf-data.zst.tmp").write_bytes(b"half")
    finish(data)
    assert state(data) == [("done", 0, None)]


def test_the_raw_file_left_after_archiving_is_cleaned_up(data: Folder) -> None:
    raw = (data.recordings / "scene.sigmf-data").read_bytes()
    finish(data)
    (data.recordings / "scene.sigmf-data").write_bytes(raw)
    finish(data)
    assert not (data.recordings / "scene.sigmf-data").exists()
    assert state(data) == [("done", 0, None)]


def test_a_detector_that_kills_the_child_is_left_out(
    data: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = "import os; from airsweeper.detectors.interference import Carrier; Carrier.examine = lambda *a: os.kill(os.getpid(), 9)"
    site = data.root / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(code)
    monkeypatch.setenv("PYTHONPATH", str(site))
    finish(data)
    assert state(data) == [("done", 0, None)]
    catalogue = Catalogue(data.catalogue)
    assert catalogue.rows("SELECT turned_off FROM analysis")[0][0] == '["carrier"]'


def test_a_child_that_hangs_is_stopped(data: Folder, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(analyse, "STALL_S", 1.0)
    analyser = Analyser(data, CONFIG)
    analyser._start("prepare", "ready", "preparing", 1)
    os.kill(analyser.children[0].process.pid, signal.SIGSTOP)
    while analyser.children:
        analyser._watch(analyser.children[0]) if analyser.children else None
    assert "took too long" in (state(data)[0][2] or "")
    analyser.close()


def test_a_damaged_recording_fails_and_others_go_on(data: Folder) -> None:
    make(data.recordings, [], 1.0, name="bad")[1].close()
    finish(data)
    archive = data.recordings / "bad.sigmf-data.zst"
    archive.write_bytes(b"\x00" * archive.stat().st_size)
    catalogue = Catalogue(data.catalogue)
    for row in catalogue.rows("SELECT id FROM recording"):
        catalogue.set_state(row["id"], "prepared")
    finish(data)
    states = {r["name"]: r["state"] for r in catalogue.rows("SELECT name, state FROM recording")}
    assert states == {"scene": "done", "bad": "failed"}


def test_removed_samples_keep_their_results(data: Folder) -> None:
    finish(data)
    catalogue = Catalogue(data.catalogue)
    assert storage.remove(data, catalogue, 1) > 0
    assert not list(data.recordings.glob("*.zst"))
    finish(data)  # a restart does not bring it back
    assert state(data) == [("removed", 0, None)]
    assert catalogue.rows("SELECT count(*) FROM signal")[0][0] == 1


def test_export_then_import(data: Folder, tmp_path: Path) -> None:
    finish(data)
    with Reader(data.recordings, read_meta(meta_path(data.recordings, "scene"))) as reader:
        export_pair(reader, tmp_path / "out", "my copy")
    catalogue = Catalogue(data.catalogue)
    assert maintain.bring_in(data, catalogue, tmp_path / "out" / "my copy.sigmf-meta") == "my-copy"
    assert (
        maintain.bring_in(data, catalogue, tmp_path / "out" / "my copy.sigmf-data") == "my-copy-2"
    )
    assert catalogue.count("ready") == 2


def test_an_export_never_replaces_its_source(data: Folder) -> None:
    before = (data.recordings / "scene.sigmf-data").read_bytes()
    arguments = ["export", "scene", "--out", str(data.recordings), "--data", str(data.root)]
    assert main(arguments) != 0
    assert (data.recordings / "scene.sigmf-data").read_bytes() == before


def test_analysing_again_prepares_what_never_was(data: Folder) -> None:
    catalogue = Catalogue(data.catalogue)
    storage.adopt(data, catalogue)
    recording = catalogue.rows("SELECT id FROM recording")[0]["id"]
    catalogue.set_state(recording, "failed")
    assert main(["reanalyse", "--data", str(data.root)]) == 0
    assert catalogue.count("ready") == 1
    finish(data)
    assert main(["reanalyse", "--data", str(data.root)]) == 0
    assert catalogue.count("prepared") == 1


def test_an_archived_import_gets_a_survey_of_its_own(data: Folder, tmp_path: Path) -> None:
    finish(data)
    other = Folder(tmp_path / "other")
    other.make()
    maintain.bring_in(other, Catalogue(other.catalogue), meta_path(data.recordings, "scene"))
    finish(other)  # which first makes the catalogue match the folder, as after a restart
    assert state(other) == [("done", 0, None)]
    assert survey_path(other.root, "scene").exists()


def test_a_cut_holds_the_signal_in_the_middle(data: Folder, tmp_path: Path) -> None:
    meta = next(maintain.covering(data, 433_190_000, 433_210_000))
    made = maintain.cut(data, meta, 433_190_000, 433_210_000, tmp_path / "out")
    assert made.centre_hz == 433_200_000
    assert abs(made.seconds - 2.0) < 0.01
    with Reader(tmp_path / "out", made) as reader:
        iq = reader.read(0, made.samples)
    spectrum = np.abs(np.fft.fft(iq)) ** 2
    hz = np.fft.fftfreq(iq.size, 1 / made.rate_hz)[np.argmax(spectrum)]
    assert abs(hz) < 20
    assert np.sort(spectrum)[-200:].sum() > 0.8 * spectrum.sum()


def test_a_cut_can_take_the_whole_width(data: Folder, tmp_path: Path) -> None:
    meta = next(maintain.covering(data, 433_190_000, 433_210_000))
    low = meta.centre_hz - meta.rate_hz // 2
    made = maintain.cut(data, meta, low, low + meta.rate_hz, tmp_path / "out")
    assert (made.rate_hz, made.samples) == (meta.rate_hz, meta.samples)


def test_a_cut_stops_at_the_edge_of_what_was_sampled(data: Folder, tmp_path: Path) -> None:
    meta = next(maintain.covering(data, 433_190_000, 433_210_000))
    top = meta.centre_hz + meta.rate_hz // 2
    made = maintain.cut(data, meta, top - 400_000, top + 5_000_000, tmp_path / "out")
    assert (made.centre_hz, made.usable_hz) == (top - 200_000, 400_000)
    with pytest.raises(ValueError, match="does not cover"):
        maintain.cut(data, meta, top, top + 1_000_000, tmp_path / "out")


def test_a_later_cut_says_when_it_starts(data: Folder, tmp_path: Path) -> None:
    meta = next(maintain.covering(data, 433_190_000, 433_210_000))
    made = maintain.cut(data, meta, 433_190_000, 433_210_000, tmp_path / "out", 0.75, 0.5)
    moved = datetime.fromisoformat(made.start) - datetime.fromisoformat(meta.start)
    assert moved.total_seconds() == pytest.approx(0.75, abs=0.001)
    assert read_meta(meta_path(tmp_path / "out", made.name)).start == made.start


def _notes(path: Path) -> list[tuple[int, int]]:
    held = json.loads(path.read_text("utf-8"))["annotations"]
    return [(n["core:sample_start"], n["core:sample_count"]) for n in held]


def test_a_cut_notes_only_the_times_on_air_that_it_holds(tmp_path: Path) -> None:
    folder = Folder(tmp_path / "data")
    folder.make()
    burst = generators()["nfm-voice"]
    placed = [Placement(burst, 433_200_000, 25.0, at, 0.5) for at in (0.5, 2.0)]
    make(folder.recordings, placed, 3.0)[1].close()
    finish(folder)
    meta = read_meta(meta_path(folder.recordings, "scene"))
    catalogue = Catalogue(folder.catalogue, readonly=True)

    def cut(start: float, seconds: float) -> tuple[Meta, list[tuple[int, int]]]:
        out = tmp_path / f"out{start}"
        made = maintain.cut(folder, meta, 433_190_000, 433_210_000, out, start, seconds, catalogue)
        return made, _notes(meta_path(out, made.name))

    # nothing was sent between the two bursts
    assert cut(1.2, 0.6)[1] == []
    # from the middle of the first burst to the middle of the second
    made, notes = cut(0.75, 1.5)
    slack = 0.11 * made.rate_hz  # a row of the waterfall
    assert np.ravel(notes) == pytest.approx(
        np.array([0, 0.25, 1.25, 0.25]) * made.rate_hz, abs=slack
    )
    assert all(first + count <= made.samples for first, count in notes)
    # the whole recording has both at their own places
    with Reader(folder.recordings, meta) as reader:
        heard = maintain.annotations(catalogue, "scene", meta)
        export_pair(reader, tmp_path / "whole", "scene", heard)
    catalogue.close()
    notes = _notes(meta_path(tmp_path / "whole", "scene"))
    assert np.ravel(notes) == pytest.approx(
        np.array([0.5, 0.5, 2.0, 0.5]) * meta.rate_hz, abs=0.11 * meta.rate_hz
    )


def _cut_notes(tmp_path: Path, placed: list[Placement], centre: int, low: int, high: int) -> Any:
    """The annotations of a cut from a recording of these signals, with what the analysis found in the whole."""
    folder = Folder(tmp_path / "data")
    if not folder.root.exists():
        folder.make()
        make(folder.recordings, placed, 2.0, centre_hz=centre)[1].close()
        finish(folder)
    catalogue = Catalogue(folder.catalogue, readonly=True)
    whole = read_meta(meta_path(folder.recordings, "scene"))
    made = maintain.cut(folder, whole, low, high, tmp_path / "out", catalogue=catalogue)
    rows = catalogue.rows("SELECT * FROM observation WHERE inside = 0")
    catalogue.close()
    path = meta_path(tmp_path / "out", made.name)
    return json.loads(path.read_text("utf-8"))["annotations"], rows, made


def test_a_cut_notes_only_the_frequencies_that_it_keeps(tmp_path: Path) -> None:
    centre = 433_000_000
    voice = generators()["nfm-voice"]
    placed = [Placement(voice, centre + hz, 25.0) for hz in (100_000, 900_000)]
    low, high = centre - 500_000, centre + 500_000
    notes, rows, made = _cut_notes(tmp_path, placed, centre, low, high)
    assert len(rows) == 2
    # the rate cannot be lowered for this range, so the file has room for a signal that the filter took out
    assert made.centre_hz + made.rate_hz // 2 > centre + 900_000
    (note,) = notes
    assert note["core:freq_lower_edge"] < centre + 100_000 < note["core:freq_upper_edge"]
    # of a signal on the edge of the range, only the part that was kept
    low = centre + 100_000
    ((note,), *_) = _cut_notes(tmp_path, placed, centre, low, low + 50_000)
    assert note["core:freq_lower_edge"] == low
    assert low < note["core:freq_upper_edge"] < low + 20_000


def test_times_at_the_ends_of_a_cut_are_noted_right(tmp_path: Path) -> None:
    catalogue = Catalogue(tmp_path / "catalogue.db")
    catalogue.store(recording(catalogue, 1), analysed(heard(446_000_000)))
    # touching each end from outside, over each end, and far shorter than a sample of the cut
    spans = [[0.0, 1.0], [0.5, 1.25], [2.0, 2.001], [3.5, 4.5], [4.0, 5.0]]
    catalogue.db.execute("UPDATE observation SET spans = ?", (json.dumps(spans),))
    made = Meta("cut", "cf32_le", 100, 446_000_000, 300, "2026-01-01T00:00:01Z", "x")
    notes = maintain.annotations(catalogue, "r1", made, start=1.0)
    catalogue.close()
    places = [(n["core:sample_start"], n["core:sample_count"]) for n in notes]
    assert places == [(0, 25), (100, 1), (250, 50)]


def test_a_cut_between_the_lines_of_a_comb_does_not_note_it(tmp_path: Path) -> None:
    centre = 433_920_000
    placed = [Placement(generators()["comb-steady"], centre, 25.0)]
    _, rows, _ = _cut_notes(tmp_path, placed, centre, centre - 100_000, centre + 100_000)
    (comb,) = [r for r in rows if r["teeth"]]
    below, above = json.loads(comb["teeth"])[3:5]
    middle = (below + above) // 2
    for hz, count in ((middle, 0), (above, 1)):
        notes, *_ = _cut_notes(tmp_path, placed, centre, hz - 10_000, hz + 10_000)
        assert len(notes) == count


def test_short_captures_within_a_second_are_all_kept(tmp_path: Path) -> None:
    class Quick(Fake):
        def capture(
            self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
        ) -> Capture:
            got = super().capture(centre_hz, rate_hz, seconds, gain, path)
            start = datetime(2026, 1, 1, microsecond=200_000 * self.captures, tzinfo=UTC)
            return replace(got, start=start)

    folder = Folder(tmp_path)
    plan = replace(PLAN, ranges_mhz=((433.0, 434.0),), seconds=0.1, visits=3)
    recorder(folder, Quick()).run([plan])
    assert len(state(folder)) == 3
    assert len(list(folder.recordings.glob("*.sigmf-data"))) == 3


def test_naming_again_changes_nothing_by_itself(data: Folder) -> None:
    finish(data)
    catalogue = Catalogue(data.catalogue)
    before = [tuple(r) for r in catalogue.rows("SELECT id, type, certainty FROM observation")]
    assert maintain.rename(catalogue, "generic") == len(before)
    assert [
        tuple(r) for r in catalogue.rows("SELECT id, type, certainty FROM observation")
    ] == before
