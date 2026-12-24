"""Offline decoder selection, without a radio or external decoder."""

from pathlib import Path

import pytest

from airsweeper.listen.decoder import Dsd


@pytest.mark.parametrize(
    "mode", ["dmr", "dpmr", "nxdn48", "nxdn96", "p25-1", "p25-2", "dstar", "x2-tdma", "ysf"]
)
def test_neo_preserves_fme_arguments(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("PATH", str(tmp_path))
    original = Dsd().command(mode, Path("input.wav"))
    assert original[0] == "dsd-fme"
    binary = tmp_path / "dsd-fme-neo"
    binary.touch(mode=0o700)
    assert Dsd().command(mode, Path("input.wav")) == ["dsd-fme-neo", *original[1:]]
    assert Dsd.program("m17") == "dsd-fme"
    (tmp_path / "dsd-neo").touch(mode=0o700)
    assert Dsd.program("ysf") == "dsd-neo"
