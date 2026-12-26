"""Run the SPA error checks in Node, which is also required by the web lint."""

import subprocess
from pathlib import Path


def test_web_app_errors() -> None:
    result = subprocess.run(
        ["node", Path(__file__).with_name("web_app_errors.mjs")],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
