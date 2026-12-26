"""Work on recordings that already exist: import, cut, export, remove, analyse again."""

from __future__ import annotations

import itertools
import json
import re
import shutil
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy import signal

from airsweeper import __version__, packs
from airsweeper.catalogue import Catalogue
from airsweeper.model import (
    FOUND_BY,
    NAMED_BY,
    Candidate,
    Certainty,
    Evidence,
    Finding,
    Measurements,
    Span,
)
from airsweeper.naming import from_findings
from airsweeper.receiver import mark
from airsweeper.sigmf import Meta, Reader, RecordingError, meta_path, read_meta, write_meta
from airsweeper.storage import Folder
from airsweeper.taxonomy import load

BLOCK_S = 1.0


def bring_in(folder: Folder, catalogue: Catalogue, path: Path, move: bool = False) -> str:
    """Check a SigMF recording and copy it into the data folder. Returns its name there."""
    source = path if path.name.endswith(".sigmf-meta") else path.with_suffix(".sigmf-meta")
    meta = read_meta(source)
    if meta.samples < meta.rate_hz // 10:
        raise RecordingError(f"{source.name}: shorter than a tenth of a second")
    with Reader(source.parent, meta) as reader:
        reader.read(0, 1000)
        reader.read(meta.samples - 1000, 1000)
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", meta.name).strip(".-")[:120] or "recording"
    name = base
    for number in itertools.count(2):
        if not meta_path(folder.recordings, name).exists():
            break
        name = f"{base}-{number}"
    ending = ".sigmf-data.zst" if meta.frames else ".sigmf-data"
    target = folder.recordings / f"{name}{ending}"
    temporary = folder.recordings / f"{name}.part"
    if move:
        shutil.move(source.parent / meta.file, temporary)
    else:
        shutil.copyfile(source.parent / meta.file, temporary)
    temporary.replace(target)
    # only the fields that airsweeper knows are kept, so an author's name or a location is not copied
    radio = re.sub(r"[^A-Za-z0-9-]+", "-", meta.radio)[:40] or "import"
    kept = replace(meta, name=name, file=target.name, radio=radio, visit=0, part=0, pass_name="")
    write_meta(folder.recordings, kept)
    if move:
        source.unlink()
    catalogue.add_recording(kept, target.stat().st_size, surveyed=False)
    return name


class _MixDown:
    """Moves a range to zero frequency and lowers the rate, block by block with no joins."""

    def __init__(self, rate_hz: int, offset_hz: int, width_hz: int) -> None:
        self.step = max(1, int(rate_hz / (1.25 * width_hz)))
        while rate_hz % self.step:
            self.step -= 1
        self.rate_hz = rate_hz // self.step
        self.offset = offset_hz / rate_hz
        half = min(width_hz / 2, 0.49 * rate_hz)
        edge = max(self.rate_hz - width_hz, 0.05 * width_hz) / 2
        count = min(4001, max(31, round(3.3 * rate_hz / edge) | 1))
        corner = min(half + edge / 2, 0.499 * rate_hz)
        self.taps = signal.firwin(count, corner, fs=rate_hz).astype(np.float32)
        self.pad = count // 2
        self.whole = self.step == 1 and width_hz >= 0.95 * rate_hz

    def block(self, seconds: float) -> int:
        return max(self.step, round(seconds * self.rate_hz) * self.step)

    def take(self, reader: Reader, at: int, count: int) -> NDArray[np.complex64]:
        begin = max(0, at - self.pad)
        iq = reader.read(begin, count + 2 * self.pad - (begin - at + self.pad))
        n = np.arange(begin, begin + iq.size, dtype=np.float64)
        iq = iq * np.exp(-2j * np.pi * ((self.offset * n) % 1.0)).astype(np.complex64)
        if not self.whole:
            iq = signal.oaconvolve(iq, self.taps, mode="same")
        return iq[at - begin : at - begin + count : self.step]


def annotations(
    catalogue: Catalogue, recording: str, made: Meta, start: float = 0.0
) -> list[dict[str, Any]]:
    """What was found in a file made from a recording, from start seconds on: a SigMF annotation for each time on air."""
    taxonomy, out = load(), []
    # a file can have room for more than was kept: beyond its usable width the filter took everything out
    half = (made.usable_hz or made.rate_hz) // 2
    low, high, end = made.centre_hz - half, made.centre_hz + half, start + made.seconds
    for row in catalogue.rows(
        "SELECT o.* FROM observation o JOIN recording r ON r.id = o.recording WHERE r.name = ?"
        " AND o.inside = 0 AND o.high_hz > ? AND o.low_hz < ? ORDER BY o.centre_hz",
        (recording, low, high),
    ):
        if teeth := json.loads(row["teeth"] or "[]"):  # nothing is sent between the lines of a comb
            aside = (row["high_hz"] - row["low_hz"] - (teeth[-1] - teeth[0])) / 2
            if not any(low - aside < hz < high + aside for hz in teeth):
                continue
        known = row["type"] in taxonomy
        parts = [Certainty(row["certainty"]).name.lower()]
        if row["found"] in FOUND_BY:
            parts.append(f"found by {FOUND_BY[row['found']]}")
        if row["basis"] in NAMED_BY:
            parts.append(f"named by {NAMED_BY[row['basis']]}")
        what = {
            "core:freq_lower_edge": max(low, row["low_hz"]),
            "core:freq_upper_edge": min(high, row["high_hz"]),
            "core:label": taxonomy[row["type"]].label if known else row["type"] or "Unknown",
            "core:comment": "; ".join(parts),
            "core:generator": f"airsweeper {__version__}",
        }
        # a signal so weak that only the average shows it has no times, and is taken as steady
        for begin, stop in json.loads(row["spans"]) or [(start, end)]:
            if min(stop, end) > max(begin, start):
                # at least one sample, however short the burst and low the rate
                first = min(made.samples - 1, max(0, round((begin - start) * made.rate_hz)))
                last = max(first + 1, min(made.samples, round((stop - start) * made.rate_hz)))
                place = {"core:sample_start": first, "core:sample_count": last - first}
                out.append(place | what)
    return sorted(out, key=lambda note: note["core:sample_start"])


def cut(
    folder: Folder,
    meta: Meta,
    low_hz: int,
    high_hz: int,
    out: Path,
    start: float = 0.0,
    seconds: float | None = None,
    catalogue: Catalogue | None = None,
) -> Meta:
    """Write part of a recording's spectrum as a small SigMF pair in 32-bit floats, with what was found there."""
    if low_hz >= high_hz:
        raise ValueError("the range must run from low to high")
    # only what was sampled: anything beyond would show a signal from the other edge
    low_hz = max(low_hz, meta.centre_hz - meta.rate_hz // 2)
    high_hz = min(high_hz, meta.centre_hz + meta.rate_hz // 2)
    if low_hz >= high_hz:
        raise ValueError("the recording does not cover this range")
    start = min(max(0.0, start), meta.seconds)
    length = min(meta.seconds - start, seconds if seconds is not None else meta.seconds)
    if length <= 0:
        raise ValueError("nothing of the recording is left at that time")
    centre = (low_hz + high_hz) // 2
    out.mkdir(parents=True, exist_ok=True)
    name = f"{meta.name}_cut_{round(low_hz / 1000)}-{round(high_hz / 1000)}"
    first, last = round(start * meta.rate_hz), round((start + length) * meta.rate_hz)
    placed = sum(count for _, count in meta.gaps) == meta.dropped
    inside = [(at - first, count) for at, count in meta.gaps if first < at < last]
    began = datetime.fromisoformat(meta.start) + timedelta(seconds=first / meta.rate_hz)
    with Reader(folder.recordings, meta) as reader:
        mixer = _MixDown(meta.rate_hz, centre - meta.centre_hz, high_hz - low_hz)
        made = replace(
            meta,
            name=name,
            start=began.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            format="cf32_le",
            rate_hz=mixer.rate_hz,
            centre_hz=centre,
            usable_hz=min(high_hz - low_hz, mixer.rate_hz),
            file=f"{name}.sigmf-data",
            frames=(),
            scale=1.0,
            scale_reason="",
            full_scale=1.0,
            # with a loss whose place is not known, nobody can say whether this part is whole
            dropped=sum(n for _, n in inside) // mixer.step if placed else None,
            gaps=tuple((at // mixer.step, count // mixer.step) for at, count in inside),
        )
        block = mixer.block(BLOCK_S)
        written = 0
        with (out / made.file).open("wb") as handle:
            for at in range(first, last, block):
                piece = mixer.take(reader, at, min(block, last - at))
                handle.write(piece.astype(np.complex64).tobytes())
                written += piece.size
    made = replace(made, samples=written)
    begun = first / meta.rate_hz
    write_meta(out, made, annotations(catalogue, meta.name, made, begun) if catalogue else ())
    return made


def covering(folder: Folder, low_hz: int, high_hz: int) -> Iterator[Meta]:
    """Every kept recording whose usable part overlaps a range."""
    for path in sorted(folder.recordings.glob("*.sigmf-meta")):
        try:
            meta = read_meta(path)
        except RecordingError:
            continue
        half = (meta.usable_hz or meta.rate_hz) / 2
        if not meta.removed and low_hz < meta.centre_hz + half and high_hz > meta.centre_hz - half:
            yield meta


def select(
    catalogue: Catalogue,
    states: Sequence[str],
    low_hz: int = 0,
    high_hz: int = 0,
    before: str = "",
    since: str = "",
    type_id: str = "",
) -> list[Any]:
    """Recordings that match every given limit."""
    query = (
        f"SELECT id, name, bytes FROM recording r WHERE state IN ({','.join('?' * len(states))})"
        " AND (? = 0 OR centre_hz + usable_hz / 2 > ?) AND (? = 0 OR centre_hz - usable_hz / 2 < ?)"
        " AND (? = '' OR start < ?) AND (? = '' OR start >= ?)"
        " AND (? = '' OR EXISTS (SELECT 1 FROM observation o WHERE o.recording = r.id AND o.type = ?))"
        " ORDER BY start"
    )
    limits = (low_hz, low_hz, high_hz, high_hz, before, before, since, since, type_id, type_id)
    return catalogue.rows(query, (*states, *limits))


def rename(catalogue: Catalogue, country: str, *, plan: packs.BandPlan | None = None) -> int:
    """Name observations again from stored evidence, using the selected band plan."""
    from airsweeper import merge

    plan = plan if plan is not None else packs.bandplan(country)
    taxonomy = load()
    count = 0
    with catalogue.transaction():
        for row in catalogue.rows("SELECT * FROM observation"):
            findings = tuple(
                Finding(
                    e["detector"],
                    e["version"],
                    Evidence(
                        e["type"], Certainty(e["certainty"]), e["score"], json.loads(e["facts"])
                    ),
                )
                for e in catalogue.rows(
                    "SELECT * FROM evidence WHERE observation = ? AND type IS NOT NULL",
                    (row["id"],),
                )
                if e["type"] in taxonomy
            )
            raw = json.loads(row["measurements"]) if row["measurements"] else None
            if raw:
                raw["waveform"] = frozenset(raw["waveform"])
            candidate = Candidate(
                id=row["id"],
                low_hz=row["low_hz"],
                high_hz=row["high_hz"],
                centre_hz=row["centre_hz"],
                snr_db=row["snr_db"],
                peak_db=row["peak_db"],
                duty=row["duty"],
                spans=tuple(Span(*span) for span in json.loads(row["spans"])),
                teeth=tuple(json.loads(row["teeth"])) if row["teeth"] else (),
            )
            measured = Measurements(**raw) if raw else None
            named = from_findings(candidate, measured, findings, plan, taxonomy)
            catalogue.db.execute(
                "UPDATE observation SET type = ?, certainty = ?, disputed = ?, hint = ?, capped = ?,"
                " basis = ? WHERE id = ?",
                (
                    named.type,
                    int(named.certainty),
                    int(named.disputed),
                    named.hint,
                    int(named.capped),
                    named.basis,
                    row["id"],
                ),
            )
            count += 1
        merge.recompute(catalogue.db)
    mark(catalogue)
    return count
