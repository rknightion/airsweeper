"""Time the real examiner on one fixed synthetic busy slice, apart from the quality gate."""

from __future__ import annotations

import argparse
import json
import os
import resource
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

import numpy as np

from airsweeper import diagnostics
from airsweeper.analyse import ONE_THREAD
from airsweeper.config import AnalysisSettings
from airsweeper.examine import Examiner
from airsweeper.sigmf import Reader, meta_path, read_meta
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement, mix, write_scene
from airsweeper.taxonomy import load
from airsweeper.telemetry import Job

CENTRE_HZ = 868_000_000
RATE_HZ = 2_400_000
SECONDS = 20
SEED = 12
TIMEOUT_S = 300


def make_recording(folder: Path) -> Path:
    """Narrow links with and without frames, intermittent devices, and one wide signal."""
    synth = generators()
    narrow = ("data", "ook-device", "mbus-2400", "pocsag")
    placements = [
        Placement(synth[narrow[i % len(narrow)]], CENTRE_HZ - 950_000 + 35_000 * i, 18 + i % 5)
        for i in range(20)
    ]
    placements.extend(
        [
            Placement(synth["e9ca"], CENTRE_HZ - 200_000, 23),
            Placement(synth["ofdm"], CENTRE_HZ + 460_000, 19, start_s=4, seconds=4),
        ]
    )
    iq = mix(placements, CENTRE_HZ, RATE_HZ, SECONDS, np.random.default_rng(SEED))
    write_scene(folder, "busy", iq, CENTRE_HZ, RATE_HZ)
    return meta_path(folder, "busy")


class _CountingExaminer(Examiner):
    def slice_step(self, survey, found):
        found, findings = super().slice_step(survey, found)
        self.candidate_count = len(found)
        return found, findings


def _value(value):
    if isinstance(value, frozenset):
        return sorted(value)
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(type(value).__name__)


def examine(recording: Path) -> None:
    """Measure each repeat in a clean examine process, using local diagnostics only."""
    limit = AnalysisSettings().memory_mb * 2**20
    resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))
    meta = read_meta(recording)
    if not meta.synthetic:
        raise ValueError("The busy benchmark only reads its synthetic fixture")
    active = diagnostics.Activity(Job())
    before = diagnostics._current.set(active)
    try:
        with Reader(recording.parent, meta) as reader:
            examiner = _CountingExaminer(reader, store_content_for=tuple(load()))
            analysis = examiner.run()
    finally:
        diagnostics._current.reset(before)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_mib = rss / (2**20 if sys.platform == "darwin" else 1024)
    if analysis.errors or analysis.not_examined:
        raise RuntimeError(f"Incomplete examine: {analysis.not_examined} missed; {analysis.errors}")
    if not examiner.candidate_count:
        raise RuntimeError("The busy slice produced no candidates")
    findings = asdict(analysis)
    del findings["took_s"]
    del findings["code_version"]
    print(
        json.dumps(
            {
                "seconds": analysis.took_s,
                "peak_mib": peak_mib,
                "candidates": examiner.candidate_count,
                "detectors": active.decoding,
                "findings": findings,
            },
            default=_value,
            sort_keys=True,
            allow_nan=False,
        )
    )


def _child(mode: str, path: Path) -> bytes:
    return subprocess.run(
        [sys.executable, __file__, mode, str(path)],
        env=os.environ | ONE_THREAD,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        check=True,
        timeout=TIMEOUT_S,
    ).stdout


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repeats", type=int, default=3, help="fresh examine processes (default: 3)"
    )
    parser.add_argument(
        "--findings", type=Path, help="write complete synthetic results for comparison"
    )
    parser.add_argument("--recording", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--make-recording", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.make_recording:
        make_recording(args.make_recording)
        return
    if args.recording:
        examine(args.recording)
        return
    if args.repeats < 1:
        parser.error("--repeats must be positive")

    with TemporaryDirectory(prefix="airsweeper-busy-") as temporary:
        folder = Path(temporary)
        # Keep generation's peak out of the parent: on Linux the child's RSS
        # high-water mark can include memory held before exec.
        _child("--make-recording", folder)
        recording = meta_path(folder, "busy")
        runs = [json.loads(_child("--recording", recording)) for _ in range(args.repeats)]

    first = runs[0]
    count = first["candidates"]
    findings = first["findings"]
    names = first["detectors"]
    if any(
        run["findings"] != findings
        or run["candidates"] != count
        or run["detectors"].keys() != names.keys()
        for run in runs[1:]
    ):
        raise RuntimeError("Examine repeats did not agree on candidates, findings or detectors")
    elapsed = median(run["seconds"] for run in runs)
    peaks = [run["peak_mib"] for run in runs]
    print(f"{SECONDS} s at {RATE_HZ:,} samples/s, seed {SEED}, {len(runs)} examine repeats")
    print(
        f"{count} candidates (including slice additions), {len(findings['observations'])} observations"
    )
    print(f"Total median {elapsed:.3f} s ({1e3 * elapsed / count:.3f} ms/candidate)")
    print("Examine seconds: " + ", ".join(f"{run['seconds']:.3f}" for run in runs))
    print(f"Child peak RSS: {median(peaks):.1f} MiB median, {max(peaks):.1f} MiB max")
    print(f"{'Detector':24} {'median s':>10} {'ms/candidate':>14}")
    times = {name: median(run["detectors"][name] for run in runs) for name in names}
    for name in sorted(times, key=times.__getitem__, reverse=True):
        print(f"{name:24} {times[name]:10.3f} {1e3 * times[name] / count:14.3f}")
    if args.findings:
        with args.findings.open("x", encoding="utf-8") as out:
            json.dump(findings, out, sort_keys=True, indent=2, allow_nan=False)
            out.write("\n")


if __name__ == "__main__":
    main()
