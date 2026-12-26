"""Records the slices of a plan with one radio. Imports nothing from the analysis."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path

import numpy as np
from scipy import fft

from airsweeper import diagnostics
from airsweeper.analyse import running
from airsweeper.catalogue import Catalogue
from airsweeper.config import Config, PassPlan, Radio
from airsweeper.plan import BACKLOG, BYTES, Slice, parts, slices
from airsweeper.sigmf import DTYPES, FULL_SCALE, Meta, recording_name, sync_folder, write_meta
from airsweeper.sources.base import Capture, RadioInfo, Source, SourceError
from airsweeper.storage import Folder, lacks_room, remove_oldest

TRIES = 3
MAX_LOSS_SHARE = 0.001
GAIN_TEST_S = 0.4
CLIPPED = 1e-4


def judge(path: Path, format_: str) -> tuple[float, NDFloat]:
    """Share of clipped values, and the averaged spectrum in dB, of a short capture."""
    raw = np.fromfile(path, DTYPES[format_]).astype(np.float32)
    if format_ == "cu8":
        raw -= 127.5
    raw /= FULL_SCALE[format_]
    clipped = float(np.mean(np.abs(raw) >= 0.985)) if raw.size else 1.0
    size = 4096
    iq = raw[: raw.size // (2 * size) * 2 * size].view(np.complex64).reshape(-1, size)
    if not len(iq):
        return 1.0, np.zeros(size)
    power = np.mean(np.abs(fft.fft(iq * np.hanning(size).astype(np.float32))) ** 2, axis=0)
    return clipped, 10 * np.log10(power + 1e-20)


type NDFloat = np.ndarray


def choose_gain(source: Source, info: RadioInfo, item: Slice, path: Path) -> float:
    """The lowest gain that is within 1 dB of the best signal-to-noise ratio and does not clip."""
    steps = [info.gains[round(i)] for i in np.linspace(0, len(info.gains) - 1, 6)]
    results: list[tuple[float, float, NDFloat]] = []
    for gain in steps:
        source.capture(item.centre_hz, item.rate_hz, GAIN_TEST_S, gain, path)
        clipped, spectrum = judge(path, info.format)
        path.unlink(missing_ok=True)
        if clipped > CLIPPED and results:
            break  # more gain only clips more
        results.append((gain, clipped, spectrum))
    strongest = np.argsort(results[-1][2] - np.median(results[-1][2]))[-40:]
    over = [float(np.mean(s[strongest]) - np.median(s)) for _, _, s in results]
    if max(over) < 6:
        return results[len(results) // 2][0]
    best = max(over)
    return next(gain for (gain, _, _), ratio in zip(results, over, strict=True) if ratio > best - 1)


class Recorder:
    def __init__(
        self,
        folder: Folder,
        config: Config,
        radio: Radio,
        everyone: Sequence[tuple[Radio, RadioInfo]],
        source: Source,
        say: Callable[[str], None] = print,
    ) -> None:
        self.folder, self.config, self.radio, self.source = folder, config, radio, source
        self.everyone = everyone
        self.info = next(info for other, info in everyone if other.label == radio.label)
        self.say = say
        folder.make()
        self.catalogue = Catalogue(folder.catalogue)
        self.catalogue.radio(radio.label, radio.driver)
        for path in folder.recordings.glob(f"*_{radio.label}.part"):
            path.unlink()  # a capture that never finished; the plan repeats it

    def run(
        self,
        passes: Sequence[PassPlan],
        *,
        on_recorded: Callable[[int, int], None] | None = None,
    ) -> None:
        """Report each new recording's place and total within its pass when requested."""
        for plan in passes:
            self._pass(plan, on_recorded)
        self._status("finished", "every pass is recorded")
        self.catalogue.close()

    def _status(self, state: str, detail: str) -> None:
        self.catalogue.status(f"record:{self.radio.label}", state, detail)

    def _pass(self, plan: PassPlan, on_recorded: Callable[[int, int], None] | None) -> None:
        everything = slices(plan, self.everyone)
        settings = json.dumps({"pass": asdict(plan), "slices": len(everything)}, sort_keys=True)
        pass_id = self.catalogue.open_pass(plan.name, settings)
        mine = [item for item in everything if item.radio == self.radio.label]
        lengths = parts(plan.seconds)
        gains: dict[int, float] = {}
        total = len(mine) * plan.visits * len(lengths)
        at = 0
        for visit in range(plan.visits):
            for item in mine:
                for part, seconds in enumerate(lengths):
                    at += 1
                    key = (self.radio.label, item.centre_hz, visit, part)
                    diagnostics.waiting(total - at)
                    if key in self.catalogue.recorded(pass_id):
                        diagnostics.log("skip", "AlreadyDone")
                        continue
                    self._wait_for_room(item, seconds)
                    where = f"{plan.name}: {at} of {total}, {item.centre_hz / 1e6:.3f} MHz"
                    self._status("recording", where)
                    if item.centre_hz not in gains:
                        gains[item.centre_hz] = self._gain(plan, item)
                    with (
                        diagnostics.operation(None, diagnostics.token()),
                        diagnostics.phase("capture"),
                    ):
                        self._one(plan, pass_id, item, visit, part, seconds, gains[item.centre_hz])
                    if on_recorded is not None:
                        on_recorded(at, total)
        expected = len(everything) * plan.visits * len(lengths)
        if len(self.catalogue.recorded(pass_id)) >= expected:
            self.catalogue.finish_pass(pass_id)

    def _gain(self, plan: PassPlan, item: Slice) -> float:
        wanted = plan.gain if plan.gain != "" else self.radio.gain
        if isinstance(wanted, int | float):
            return float(wanted)
        path = self.folder.recordings / f"gain_{self.radio.label}.part"
        try:
            return choose_gain(self.source, self.info, item, path)
        finally:
            path.unlink(missing_ok=True)

    def _wait_for_room(self, item: Slice, seconds: float) -> None:
        wanted = item.rate_hz * seconds * BYTES[self.info.format]
        paused = False
        while True:
            why = lacks_room(self.folder, self.config, wanted, paused)
            if why and remove_oldest(self.folder, self.config, self.catalogue, wanted):
                why = lacks_room(self.folder, self.config, wanted, paused)
            waiting = self.catalogue.count("ready", self.radio.label)
            if why is None and waiting >= BACKLOG and running(self.folder):
                why = "waiting for earlier recordings to be compressed"
            if why is None:
                return
            if not paused:
                self.say(f"{self.radio.label}: paused, {why}")
            paused = True
            self._status("paused", why)
            time.sleep(2.0)

    def _one(
        self,
        plan: PassPlan,
        pass_id: int,
        item: Slice,
        visit: int,
        part: int,
        seconds: float,
        gain: float,
    ) -> None:
        wanted = round(seconds * item.rate_hz)
        best: tuple[Capture, Path] | None = None
        base = self.folder.recordings
        for attempt in range(TRIES):
            path = base / f"try{attempt}_{self.radio.label}.part"
            try:
                got = self.source.capture(item.centre_hz, item.rate_hz, seconds, gain, path)
            except SourceError as error:
                path.unlink(missing_ok=True)
                self._status("retrying", str(error))
                if attempt == TRIES - 1 and best is None:
                    raise
                diagnostics.log("retry", error)
                time.sleep(2.0 * (attempt + 1))
                continue
            missing = _missing(got, wanted)
            if best is None or missing < _missing(best[0], wanted):
                if best:
                    best[1].unlink(missing_ok=True)
                best = (got, path)
            else:
                path.unlink(missing_ok=True)
            # time alone proves nothing: the last samples can come late without any loss
            slow = got.dropped is None and got.elapsed > 1.02 * seconds + 0.5
            if missing <= MAX_LOSS_SHARE * wanted and not slow:
                break
        assert best is not None
        got, path = best
        name = recording_name(got.start, item.centre_hz, self.radio.label)
        with path.open("rb+") as handle:
            os.fsync(handle.fileno())
        path.replace(base / f"{name}.sigmf-data")
        sync_folder(base)
        meta = Meta(
            name=name,
            format=self.info.format,
            rate_hz=item.rate_hz,
            centre_hz=item.centre_hz,
            samples=got.samples,
            start=got.start.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            file=f"{name}.sigmf-data",
            radio=self.radio.label,
            usable_hz=item.usable_hz,
            gain=gain,
            dropped=got.dropped,
            gaps=got.gaps,
            pass_name=plan.name,
            visit=visit,
            part=part,
            synthetic=self.radio.driver == "synthetic",
        )
        write_meta(base, meta)
        size = (base / meta.file).stat().st_size
        self.catalogue.add_recording(meta, size, self.radio.driver, pass_id)
        if op := diagnostics.current():
            op.seconds = meta.seconds


def _missing(got: Capture, wanted: int) -> int:
    return wanted - got.samples + (got.dropped or 0)
