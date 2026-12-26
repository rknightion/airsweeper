"""The demo: an invented sweep, analysed for real."""

from __future__ import annotations

import json
import time
from pathlib import Path

from airsweeper import packs
from airsweeper.analyse import Analyser
from airsweeper.catalogue import Catalogue
from airsweeper.config import load
from airsweeper.model import Certainty
from airsweeper.record import Recorder
from airsweeper.sources.synthetic import Synthetic, demo_ranges, world
from airsweeper.storage import Folder
from airsweeper.taxonomy import load as load_types

SETTINGS = """# Made by "airsweeper demo". Every signal in this folder is invented.
country = "{country}"
{bandplan}
[storage]
reserve_gb = 1

[[radio]]
label = "synthetic"
driver = "synthetic"
gain = 0

[web]
share_samples = true  # nothing in them is real

[[pass]]
name = "demo"
seconds = {seconds}
ranges_mhz = {ranges}
"""


def run(
    root: Path,
    seconds: float,
    web: bool,
    country: str | None = None,
    check: bool = False,
    *,
    bandplan: Path | None = None,
) -> int:
    folder = Folder(root)
    folder.make()
    if country is None:
        country = "uk" if "uk" in packs.available() else "generic"
    ranges = [list(pair) for pair in demo_ranges()]
    path_setting = (
        f"bandplan = {json.dumps(str(bandplan), ensure_ascii=False)}\n" if bandplan else ""
    )
    folder.config.write_text(
        SETTINGS.format(
            country=country, bandplan=path_setting, seconds=float(seconds), ranges=ranges
        ),
        encoding="utf-8",
    )
    config = load(folder.config)
    radio = config.radios[0]
    source = Synthetic()
    began = time.monotonic()

    def recorded(number: int, total: int) -> None:
        print(f"recorded {number} of {total}", flush=True)

    print(f"making {len(ranges)} synthetic recordings of {seconds:g} s", flush=True)
    recorder = Recorder(folder, config, radio, [(radio, source.describe())], source)
    recorder.run(config.passes, on_recorded=recorded)
    print("analysing them", flush=True)
    analyser = Analyser(folder, config, preparers=2, examiners=2)
    try:
        total = analyser.catalogue.count("ready") + analyser.catalogue.count("prepared")
        done = 0

        def analysed() -> None:
            nonlocal done
            done += 1
            print(f"analysed {done} of {total}", flush=True)

        analyser.run(once=True, on_analysed=analysed)
    finally:
        analyser.close()
    print(f"finished in {time.monotonic() - began:.0f} s\n", flush=True)
    summary(folder)
    lost = missed(folder) if check else []
    for text in lost:
        print(f"not found: {text}")
    if lost:
        return 1
    if web:
        from airsweeper.web import serve

        serve(folder, config)
    return 0


def missed(folder: Folder) -> list[str]:
    """Signals of the demo that did not get their right name."""
    types = load_types()
    catalogue = Catalogue(folder.catalogue, readonly=True)
    heard = catalogue.rows("SELECT low_hz, high_hz, type FROM observation")
    stored = [row["text"] for row in catalogue.rows("SELECT text FROM content")]
    catalogue.close()
    out = [f"nothing should be: {len(stored)} messages were stored"] if stored else []
    for generator, hz, _ in world():
        middle = hz + generator.offset_hz
        names = {
            row["type"]
            for row in heard
            if row["low_hz"] - 5000 <= middle <= row["high_hz"] + 5000 and row["type"]
        }
        known = generator.type in types
        if known and not any(types.is_a(name, generator.type) for name in names):
            out.append(f"{generator.type} at {hz / 1e6:.3f} MHz, named {sorted(names)}")
    return out


def summary(folder: Folder) -> None:
    types = load_types()
    catalogue = Catalogue(folder.catalogue, readonly=True)
    for row in catalogue.rows("SELECT * FROM signal ORDER BY centre_hz"):
        label = types[row["type"]].label if row["type"] else "unknown"
        level = Certainty(row["certainty"]).name.lower()
        print(f"{row['centre_hz'] / 1e6:12.4f} MHz  {level:9}  {label}")
    catalogue.close()
