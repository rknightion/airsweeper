"""Drive the Spectrum and Unknown views with generated display data."""

import subprocess
from pathlib import Path


def test_web_app_spectrum() -> None:
    result = subprocess.run(
        ["node", Path(__file__).with_name("web_app_spectrum.mjs")],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
