"""The data folder: where things are, how full it is, and how recordings are removed or adopted."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, replace
from pathlib import Path

from airsweeper.catalogue import Catalogue
from airsweeper.config import Config
from airsweeper.sigmf import RecordingError, meta_path, read_meta, write_meta

GB = 1_000_000_000


@dataclass(frozen=True, slots=True)
class Folder:
    root: Path

    @property
    def recordings(self) -> Path:
        return self.root / "recordings"

    @property
    def catalogue(self) -> Path:
        return self.root / "catalogue.db"

    @property
    def config(self) -> Path:
        return self.root / "config.toml"

    @property
    def working(self) -> Path:
        return self.root / "working"

    def make(self) -> None:
        for folder in (self.recordings, self.root / "spectra", self.working):
            folder.mkdir(parents=True, exist_ok=True)

    def free(self) -> int:
        return shutil.disk_usage(self.root).free

    def used(self) -> int:
        return sum(entry.stat().st_size for entry in self.recordings.iterdir() if entry.is_file())


def survey_path(root: Path, name: str) -> Path:
    return root / "spectra" / f"{name}.npz"


def is_prepared(folder: Folder, name: str) -> bool:
    """Whether a recording is archived and has a survey, so that only the examination is left."""
    try:
        meta = read_meta(meta_path(folder.recordings, name))
    except RecordingError:
        return False
    return bool(meta.frames) and survey_path(folder.root, name).exists()


def lacks_room(
    folder: Folder, config: Config, wanted: float = 0, paused: bool = False
) -> str | None:
    """Why there is no room for wanted more bytes, or None. Once paused, 5% more room is needed to go on."""
    margin = 1.05 if paused else 1.0
    reserve = config.storage.reserve_gb * GB
    if folder.free() - wanted < reserve * margin:
        return f"less than {config.storage.reserve_gb:g} GB would be left free on the disk"
    limit = config.storage.limit_gb * GB
    if limit and folder.used() + wanted > limit / margin:
        return f"recordings have reached the limit of {config.storage.limit_gb:g} GB"
    return None


def remove(folder: Folder, catalogue: Catalogue, recording: int) -> int:
    """Delete the samples of a recording and keep its results. Returns the bytes freed."""
    row = catalogue.rows("SELECT name, bytes FROM recording WHERE id = ?", (recording,))[0]
    path = meta_path(folder.recordings, row["name"])
    if path.exists():
        meta = read_meta(path)
        write_meta(folder.recordings, replace(meta, removed=True))
        catalogue.set_state(recording, "removed")
        (folder.recordings / meta.file).unlink(missing_ok=True)
    else:
        catalogue.set_state(recording, "removed")
    return row["bytes"]


def remove_oldest(folder: Folder, config: Config, catalogue: Catalogue, wanted: float = 0) -> int:
    """Only when the user asked for it: make room for wanted bytes by deleting the oldest analysed samples."""
    count = 0
    while config.storage.delete_oldest and lacks_room(folder, config, wanted, paused=True):
        rows = catalogue.rows(
            "SELECT id FROM recording WHERE state = 'done' ORDER BY start LIMIT 1"
        )
        if not rows:
            break
        remove(folder, catalogue, rows[0]["id"])
        count += 1
    return count


def adopt(folder: Folder, catalogue: Catalogue) -> list[str]:
    """Make the catalogue match the metadata files, which are the truth. Returns the names of damaged ones."""
    damaged = []
    present = set()
    for path in sorted(folder.recordings.glob("*.sigmf-meta")):
        try:
            meta = read_meta(path)
        except RecordingError:
            damaged.append(path.name)
            continue
        present.add(meta.name)
        data = folder.recordings / meta.file
        if meta.removed:
            data.unlink(missing_ok=True)
            catalogue.add_recording(meta, 0)
            continue
        if not data.exists():
            damaged.append(path.name)
            continue
        for ending in (".sigmf-data", ".sigmf-data.zst", ".sigmf-data.zst.tmp"):
            other = folder.recordings / f"{meta.name}{ending}"
            if other.name != meta.file:
                other.unlink(missing_ok=True)
        surveyed = survey_path(folder.root, meta.name).exists()
        catalogue.add_recording(meta, data.stat().st_size, surveyed=surveyed)
    return damaged
