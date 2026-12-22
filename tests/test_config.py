"""config.toml."""

from __future__ import annotations

from pathlib import Path

import pytest

from airsweeper.config import DEFAULT_PASSES, Config, ConfigError, load


def read(folder: Path, text: str) -> Config:
    path = folder / "config.toml"
    path.write_text(text)
    return load(path)


def test_no_file_means_defaults(tmp_path: Path) -> None:
    config = load(tmp_path / "config.toml")
    assert config.passes == DEFAULT_PASSES
    assert config.content.store_for == ()
    assert config.web.listen == "127.0.0.1"


def test_a_full_file(tmp_path: Path) -> None:
    config = read(
        tmp_path,
        """
country = "uk"
[storage]
reserve_gb = 5
[[radio]]
label = "loft-1"
driver = "airspy"
gain = 14
[[pass]]
name = "one"
ranges_mhz = [[430, 440], [868, 870.5]]
seconds = 20
""",
    )
    assert config.storage.reserve_gb == 5.0
    assert config.radios[0].gain == 14
    assert config.passes[0].ranges_mhz == ((430.0, 440.0), (868.0, 870.5))


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("contry = 'uk'", "contry"),
        ("[storage]\nreserve = 5", "reserve"),
        ("[storage]\nreserve_gb = 'much'", "reserve_gb"),
        ("[storage]\nlossless = 1", "lossless"),
        ("[[radio]]\nlabel = 'a'", "driver"),
        ("[[radio]]\nlabel = 'a'\ndriver = 'x'\ngain = 'loud'", "gain"),
        ("[[radio]]\nlabel = 'a b'\ndriver = 'x'", "label"),
        ("[[pass]]\nname = 'p'\nranges_mhz = [[2, 1]]", "low to high"),
        ("[[pass]]\nname = 'p'\nseconds = 0", "seconds"),
        ("country = ", "config.toml"),
    ],
)
def test_mistakes_are_named(tmp_path: Path, text: str, says: str) -> None:
    with pytest.raises(ConfigError, match=says):
        read(tmp_path, text)
