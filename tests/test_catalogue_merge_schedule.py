"""Clustering and the examine child to coordinator hand-off, using generated data."""

from __future__ import annotations

import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from airsweeper import analyse, merge
from airsweeper.catalogue import Analysis, Catalogue
from airsweeper.config import Config
from airsweeper.model import Certainty
from airsweeper.sigmf import archive
from airsweeper.storage import Folder, survey_path
from airsweeper.taxonomy import SignalType, Taxonomy
from tests.helpers import record as make_recording
from tests.test_catalogue import analysed, heard, recording

HZ = 300_000_000


def test_cluster_prunes_without_changing_mixed_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    taxonomy = Taxonomy({"wide": SignalType("wide", "Wide", "test", "signal", "", wide=True)}, {})
    c = Catalogue(tmp_path / "catalogue.db")
    try:
        c.store(
            recording(c, 1, HZ),
            analysed(
                heard(HZ, width=4_000),
                heard(HZ + 1_500, width=4_000),  # at the absolute limit
                heard(HZ + 200_000, width=80_000),
                heard(HZ + 220_000, width=80_000),  # at the width-dependent limit
                heard(HZ + 250_000, width=4_000),  # outside the small width's reach
                heard(HZ + 300_000, width=4_000),
                heard(HZ + 300_000, width=4_000, teeth=(HZ + 300_000,)),
                heard(HZ + 2_000_000, width=1_000_000),
                heard(HZ + 2_950_000, width=1_000_000),
                *(
                    heard(HZ + offset, "comb-steady", width=800_000, teeth=_teeth(offset))
                    for offset in (5_000_000, 5_600_000)
                ),
                *(
                    heard(HZ + offset, "hopping", width=800_000, teeth=_teeth(offset))
                    for offset in (10_000_000, 10_100_000, 11_000_000)
                ),
            ),
        )
        c.db.execute(
            "UPDATE observation SET type = 'wide', certainty = ? WHERE id IN (8, 9)",
            (Certainty.MEASURED,),
        )
        rows = c.rows(
            "SELECT o.*, r.start FROM observation o JOIN recording r ON r.id = o.recording"
        )
    finally:
        c.close()
    same = merge.same
    distances = []

    def compare(centre: float, width: float, other_centre: float, other_width: float) -> bool:
        distances.append(abs(centre - other_centre))
        return same(centre, width, other_centre, other_width)

    monkeypatch.setattr(merge, "same", compare)
    groups = [tuple(row["id"] for row in g.observations) for g in merge.cluster(rows, taxonomy)]
    assert groups == [(1, 2), (3, 4), (5,), (6,), (7,), (8, 9), (10, 11), (12, 13), (14,)]
    assert distances and max(distances) < 100_000, "narrow clustering compared distant centres"


def _teeth(offset: int) -> tuple[int, ...]:
    return tuple(HZ + offset + step for step in (-100_000, 0, 100_000))


def generated_analysis() -> Analysis:
    return analysed(heard(HZ, "carrier"), heard(HZ + 50_000), heard(HZ + 100_000))


@pytest.fixture
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Folder:
    folder = Folder(tmp_path / "data")
    folder.make()
    meta, reader = make_recording(folder.recordings, [], 0.1, centre_hz=HZ)
    reader.close()
    archive(folder.recordings, meta, noise_rms=0.01, lossless=True)
    survey_path(folder.root, meta.name).touch()  # the generated analysis stands in for detection
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "import os\n"
        "from airsweeper.examine import Examiner\n"
        "from tests.test_catalogue_merge_schedule import analysed, generated_analysis\n"
        "Examiner.run = lambda self: analysed() if os.getenv('EMPTY_EXAMINE') else generated_analysis()\n"
    )
    monkeypatch.setenv("PYTHONPATH", f"{site}:{Path(__file__).resolve().parents[1]}")
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "1")
    monkeypatch.delenv("EMPTY_EXAMINE", raising=False)
    return folder


def _derived(c: Catalogue) -> tuple[Counter, Counter]:
    """Compare every merge-owned field and relationship without allocation ids."""
    signals = Counter()
    for row in c.rows(
        "SELECT s.id, s.centre_hz, s.width_hz, s.type, s.certainty, s.first, s.last, s.visits,"
        " s.best_snr_db, s.disputed, g.signature, g.size FROM signal s"
        " LEFT JOIN unknown_group g ON g.id = s.unknown_group"
    ):
        fields = tuple(row)[1:]
        types = tuple(
            tuple(r)
            for r in c.rows(
                "SELECT type, certainty, visits, last FROM signal_type WHERE signal = ? ORDER BY rowid",
                (row["id"],),
            )
        )
        signals[fields, types] += 1
    return signals, Counter(map(tuple, c.rows("SELECT signature, size FROM unknown_group")))


def test_examine_child_defers_merge_until_restarted_analyser_runs(data: Folder) -> None:
    start = analyse.Analyser(data, Config())
    try:
        child = start.catalogue.claim("prepared", "examining")
        assert child is not None
    finally:
        start.close()
    subprocess.run(
        [
            sys.executable,
            "-m",
            "airsweeper",
            "_job",
            "examine",
            child["name"],
            "--data",
            str(data.root),
            "--recording",
            str(child["id"]),
            "--limit",
            "30",
        ],
        check=True,
        stdin=subprocess.DEVNULL,
        timeout=45,
    )
    resumed = analyse.Analyser(data, Config())
    try:
        c = resumed.catalogue
        assert c.count("done") == 1
        assert len(c.rows("SELECT * FROM observation")) == 3
        assert _derived(c) == (Counter(), Counter()), "examine child merged before the coordinator"
        resumed.run(once=True)  # nothing is queued, but the analysis was committed before the stop
        actual = _derived(c)
        assert len(actual[0]) == 3
        assert [r["size"] for r in c.rows("SELECT size FROM unknown_group")] == [2]
        with c.transaction():
            c.db.execute("DELETE FROM signal")
            merge.recompute(c.db)
        assert _derived(c) == actual
    finally:
        resumed.close()


def test_empty_reanalysis_removes_only_unsupported_signals_before_compare(
    data: Folder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EMPTY_EXAMINE", "1")
    runner = analyse.Analyser(data, Config())
    try:
        c = runner.catalogue
        (first,) = c.rows("SELECT id FROM recording")
        c.store(first["id"], generated_analysis())
        c.store(recording(c, 1, HZ), analysed(heard(HZ, "carrier"), heard(HZ + 200_000)))
        c.set_state(first["id"], "prepared")
        compared = []
        mark = analyse.mark

        def compare(catalogue: Catalogue) -> int:
            compared.append(_derived(catalogue))
            return mark(catalogue)

        monkeypatch.setattr(analyse, "mark", compare)
        runner.run(once=True)
        assert c.count("done") == 2
        assert [
            tuple(r) for r in c.rows("SELECT centre_hz, visits FROM signal ORDER BY centre_hz")
        ] == [
            (HZ, 1),
            (HZ + 200_000, 1),
        ]
        assert not c.rows("SELECT * FROM unknown_group")
        assert compared[-1] == _derived(c), "receiver comparison did not see the final merge"
    finally:
        runner.close()
