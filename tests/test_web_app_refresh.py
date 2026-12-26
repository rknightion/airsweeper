"""Run the Spectrum polling regression in Node, using the real page modules."""

import subprocess
from pathlib import Path


def test_web_app_refresh() -> None:
    result = subprocess.run(
        ["node", Path(__file__).with_name("web_app_refresh.mjs")],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
