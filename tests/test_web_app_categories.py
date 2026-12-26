"""Check category names in the rendered signal views with generated display data."""

import subprocess
from pathlib import Path


def test_web_app_categories() -> None:
    result = subprocess.run(
        ["node", Path(__file__).with_name("web_app_categories.mjs")],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
