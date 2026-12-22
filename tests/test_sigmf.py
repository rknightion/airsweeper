"""Recordings on disk."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from airsweeper.sigmf import (
    Meta,
    Reader,
    RecordingError,
    archive,
    choose_scale,
    export_pair,
    meta_path,
    read_meta,
    write_iq,
    write_meta,
)

RATE = 20_000


def make(
    folder: Path, format_: str = "ci16_le", noise: float = 0.001, seconds: float = 2.5
) -> Meta:
    rng = np.random.default_rng(3)
    count = round(RATE * seconds)
    iq = (rng.standard_normal((count, 2)) @ np.array([1, 1j]) * noise).astype(np.complex64)
    meta = Meta("r", format_, RATE, 100_000_000, 0, "2026-01-01T00:00:00Z", "")
    return write_iq(folder, meta, iq)


@pytest.mark.parametrize("format_", ["ci16_le", "ci8", "cu8", "cf32_le"])
def test_archive_reads_back(tmp_path: Path, format_: str) -> None:
    meta = make(tmp_path, format_, noise=0.05)
    with Reader(tmp_path, meta) as reader:
        before = reader.read(0, meta.samples)
    packed = archive(tmp_path, meta, 0.05, lossless=True)
    assert read_meta(meta_path(tmp_path, "r")) == packed
    assert len(packed.frames) == 3
    with Reader(tmp_path, packed) as reader:
        assert np.array_equal(reader.read(0, meta.samples), before)
        assert np.array_equal(reader.read(19_990, 30), before[19_990:20_020])


def test_sixteen_bits_become_eight_when_that_costs_nothing(tmp_path: Path) -> None:
    meta = make(tmp_path, noise=0.001)  # 33 steps of floor
    with Reader(tmp_path, meta) as reader:
        before = reader.read(0, meta.samples)
    packed = archive(tmp_path, meta, 0.001, lossless=False)
    assert packed.format == "ci8"
    with Reader(tmp_path, packed) as reader:
        error = reader.read(0, meta.samples) - before
    added = np.mean(np.abs(error) ** 2) / np.mean(np.abs(before) ** 2)
    assert 10 * np.log10(1 + added) < 0.05


def test_a_quiet_floor_or_a_strong_burst_keeps_sixteen_bits(tmp_path: Path) -> None:
    meta = make(tmp_path, noise=0.001)
    with Reader(tmp_path, meta) as reader:
        assert choose_scale(reader, 2.9 / 32768)[0] == 0
        # the true level clips nothing; a floor said to be far lower would clip everything
        assert choose_scale(reader, 0.001)[0] > 0
        assert choose_scale(reader, 0.001 / 60)[0] == 0


def test_damage_is_an_error(tmp_path: Path) -> None:
    packed = archive(tmp_path, make(tmp_path), 0.001, lossless=False)
    path = tmp_path / packed.file
    data = bytearray(path.read_bytes())
    data[packed.frames[1] + 20 : packed.frames[1] + 60] = bytes(40)
    path.write_bytes(data)
    with Reader(tmp_path, packed) as reader:
        reader.read(0, 100)
        with pytest.raises(RecordingError):
            reader.read(RATE, 100)


def test_foreign_and_hostile_metadata(tmp_path: Path) -> None:
    meta = make(tmp_path)
    path = meta_path(tmp_path, "r")
    document = json.loads(path.read_text())
    document["global"] = {
        k: v for k, v in document["global"].items() if not k.startswith("airsweeper")
    }
    path.write_text(json.dumps(document))
    assert read_meta(path).samples == meta.samples
    document["global"]["airsweeper:file"] = "../../etc/passwd"
    path.write_text(json.dumps(document))
    with pytest.raises(RecordingError):
        read_meta(path)


def test_export_is_a_plain_pair(tmp_path: Path) -> None:
    packed = archive(tmp_path, make(tmp_path), 0.001, lossless=False)
    with Reader(tmp_path, packed) as reader:
        out = export_pair(reader, tmp_path / "out", "x")
        expected = reader.raw(0, packed.samples)
    with Reader(tmp_path / "out", read_meta(tmp_path / "out" / "x.sigmf-meta")) as reader:
        assert np.array_equal(reader.raw(0, out.samples), expected)


def test_a_short_file_is_refused(tmp_path: Path) -> None:
    meta = make(tmp_path)
    write_meta(tmp_path, replace(meta, samples=meta.samples + 1))
    with pytest.raises(RecordingError):
        Reader(tmp_path, read_meta(meta_path(tmp_path, "r")))
