"""Export the phase of a synthetic recording through the record command."""

import os
import subprocess
import sys

import pytest

from airsweeper import cli
from tests.test_telemetry import signals

pytest_plugins = ("tests.test_telemetry",)


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("OTEL_"):
            monkeypatch.delenv(key)


def test_record_command_exports_capture_phase(receiver, tmp_path, monkeypatch):
    monkeypatch.delenv("AIRSWEEPER_FOUND", raising=False)
    config = tmp_path / "config.toml"
    config.write_text(
        """
[storage]
reserve_gb = 0

[[radio]]
label = "synthetic"
driver = "synthetic"
gain = 0

[[pass]]
name = "capture"
seconds = 0.01
ranges_mhz = [[28.0, 28.1]]
""",
        encoding="utf-8",
    )
    assert cli.main(["record", "--data", str(tmp_path), "--config", str(config)]) == 0
    logs, spans, metrics = signals(receiver)
    (recording,) = [span for span in spans if span.name == "recording"]
    phases = {
        attr.value.string_value
        for log in logs
        if log.span_id == recording.span_id and log.body.string_value == "phase"
        for attr in log.attributes
        if attr.key == "radio.phase"
    }
    assert phases == {"capture"}, f"recorder phase events: {sorted(phases)}"
    stages = {
        attr.value.string_value
        for metric in metrics
        if metric.name == "radio.job.stage.duration"
        for point in metric.histogram.data_points
        for attr in point.attributes
        if attr.key == "radio.phase"
    }
    assert "capture" in stages and "process" not in stages


def test_telemetry_cli_rejects_record_phase():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "airsweeper.telemetry",
            "--phase",
            "record",
            "--",
            sys.executable,
            "-c",
            "print('child ran')",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 2
    assert "argument --phase: invalid choice: 'record'" in result.stderr
    assert "'capture'" in result.stderr and "'process'" in result.stderr
    assert not result.stdout
