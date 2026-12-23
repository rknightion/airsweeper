"""Works through recordings: prepares and examines each in a child process of its own.

A child that ends gives back all its memory. If it dies, only its recording is affected: the parent reads which step it
was in, leaves out the detector that killed it, and tries again.
"""

from __future__ import annotations

import fcntl
import os
import resource
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from airsweeper.catalogue import Catalogue
from airsweeper.config import Config
from airsweeper.examine import Examiner, prepare
from airsweeper.receiver import mark
from airsweeper.sigmf import Reader, meta_path, read_meta
from airsweeper.storage import Folder, adopt, remove_oldest

STALL_S = 120.0
COMPARE_S = 600.0
SHORTEST_LIMIT_S = 300.0
PREPARE_MB = 1024
# each thread of the maths library sets aside memory that counts towards the limit, and gains little here
ONE_THREAD = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}


class Busy(Exception):
    """Another analyse process has this data folder."""


def running(folder: Folder) -> bool:
    """Whether an analyse process has this data folder."""
    try:
        with (folder.root / "analyse.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


@dataclass(slots=True)
class _Child:
    process: subprocess.Popen[bytes]
    kind: str
    recording: int
    name: str
    limit: float
    mhz: float
    began: float = field(default_factory=time.monotonic)
    step: str = ""
    changed: float = field(default_factory=time.monotonic)
    killed: str = ""


class Analyser:
    def __init__(
        self,
        folder: Folder,
        config: Config,
        preparers: int = 1,
        examiners: int = 1,
        config_path: Path | None = None,
    ) -> None:
        self.folder = folder
        self.config = config
        self.config_path = config_path
        most = max(1, (os.cpu_count() or 2) - 1)
        self.preparers, self.examiners = min(preparers, most), min(examiners, most)
        self.off: dict[int, set[str]] = {}
        self.children: list[_Child] = []
        self.said: str | None = None
        self.compared: tuple[int, int | None] | None = None
        self.compared_at = 0.0
        folder.make()
        self._lock = (folder.root / "analyse.lock").open("a")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Busy("another airsweeper is already analysing this folder") from error
        self.catalogue = Catalogue(folder.catalogue)
        self.catalogue.put_back_running()
        self.damaged = adopt(folder, self.catalogue)

    def close(self) -> None:
        for child in self.children:
            child.process.kill()
            child.process.wait()
        self.children.clear()
        self.catalogue.status("analyse", "stopped")
        self.catalogue.put_back_running()
        self.catalogue.close()
        self._lock.close()

    def run(self, once: bool = False) -> None:
        while True:
            self._start("prepare", "ready", "preparing", self.preparers)
            self._start("examine", "prepared", "examining", self.examiners)
            self._say()
            self._compare()
            if not self.children:
                if once:
                    return
                time.sleep(1.0)
            for child in list(self.children):
                self._watch(child)
            time.sleep(0.05)

    def _compare(self) -> None:
        """Compare the slices when results are new: at once when idle, else now and then."""
        if self.children and time.monotonic() - self.compared_at < COMPARE_S:
            return
        row = self.catalogue.rows(
            "SELECT (SELECT count(*) FROM analysis), max(id) FROM observation"
        )[0]
        if tuple(row) != self.compared:
            self.compared = tuple(row)
            mark(self.catalogue)
        self.compared_at = time.monotonic()

    def _say(self) -> None:
        """Tell the page what is being worked on, when that has changed."""
        places = sorted({child.mhz for child in self.children})
        said = " and ".join(f"{mhz:.2f}" for mhz in places)
        if said != self.said:
            self.said = said
            self.catalogue.status(
                "analyse", "working" if said else "waiting", said and f"{said} MHz"
            )

    def _start(self, kind: str, state: str, running_state: str, most: int) -> None:
        while sum(child.kind == kind for child in self.children) < most:
            row = self.catalogue.claim(state, running_state)
            if row is None:
                return
            limit = max(SHORTEST_LIMIT_S, self.config.analysis.time_factor * row["seconds"])
            argv = [sys.executable, "-m", "airsweeper", "_job", kind, row["name"]]
            argv += ["--data", str(self.folder.root), "--country", self.config.country]
            argv += ["--limit", str(limit), "--recording", str(row["id"])]
            if self.config_path:
                argv += ["--config", str(self.config_path)]
            for name in sorted(self.off.get(row["id"], ())):
                argv += ["--off", name]
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, env=os.environ | ONE_THREAD)
            mhz = row["centre_hz"] / 1e6
            self.children.append(_Child(process, kind, row["id"], row["name"], limit, mhz))

    def _watch(self, child: _Child) -> None:
        code = child.process.poll()
        path = step_path(self.folder, child.name, child.kind)
        try:
            said = path.read_text()
        except OSError:
            said = ""
        if code is None:
            now = time.monotonic()
            if said != child.step:
                child.step, child.changed = said, now
            if now - child.changed > STALL_S or now - child.began > 1.5 * child.limit + STALL_S:
                child.killed = "took too long"
                child.process.kill()
            return
        self.children.remove(child)
        path.unlink(missing_ok=True)
        if code == 0:
            self.off.pop(child.recording, None)
            if child.kind == "prepare":
                self.catalogue.set_state(child.recording, "prepared")
                meta = read_meta(meta_path(self.folder.recordings, child.name))
                size = (self.folder.recordings / meta.file).stat().st_size
                self.catalogue.add_recording(meta, size)
                raw = self.folder.recordings / f"{child.name}.sigmf-data"
                if raw.name != meta.file:  # only now that both records name the archive
                    raw.unlink(missing_ok=True)
            remove_oldest(self.folder, self.config, self.catalogue)
            return
        step = said.split("|", 1)[-1]
        why = child.killed or ("was killed" if code < 0 else "failed")
        if child.kind == "examine" and step.startswith("detector:"):
            self.off.setdefault(child.recording, set()).add(step.removeprefix("detector:"))
            self.catalogue.db.execute(
                "UPDATE recording SET state = 'prepared' WHERE id = ?", (child.recording,)
            )
            return
        back = "ready" if child.kind == "prepare" else "prepared"
        self.catalogue.failed(child.recording, back, f"{child.kind}: {step or 'start'} {why}")


def step_path(folder: Folder, name: str, kind: str) -> Path:
    return folder.working / f"{name}.{kind}"


def job(
    folder: Folder,
    kind: str,
    name: str,
    recording: int,
    country: str,
    limit: float,
    off: Sequence[str],
    config: Config,
) -> None:
    """The whole life of a child process."""

    megabytes = PREPARE_MB if kind == "prepare" else config.analysis.memory_mb
    resource.setrlimit(resource.RLIMIT_DATA, (megabytes * 2**20, megabytes * 2**20))
    os.nice(5)
    path = step_path(folder, name, kind)
    count = 0

    def step(what: str) -> None:
        nonlocal count
        count += 1
        path.write_text(f"{count}|{what}")

    step("start")
    meta = read_meta(meta_path(folder.recordings, name))
    if kind == "prepare":
        prepare(folder.root, meta, config.storage.lossless)
        return
    with Reader(folder.recordings, meta) as reader:
        analysis = Examiner(
            reader,
            country=country,
            store_content_for=config.content.store_for,
            off=off,
            step=step,
            deadline=time.monotonic() + limit,
        ).run()
    step("store")
    catalogue = Catalogue(folder.catalogue)
    catalogue.store(recording, analysis)
    catalogue.close()
