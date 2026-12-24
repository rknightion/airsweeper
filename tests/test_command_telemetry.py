"""Opt-in diagnostics at the CLI and across the actual analysis worker boundary."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from opentelemetry.exporter.otlp.proto.http import trace_exporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from airsweeper import bench, cli, diagnostics
from airsweeper.catalogue import Catalogue
from airsweeper.storage import Folder
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement
from tests.helpers import record
from tests.test_telemetry import signals

pytest_plugins = ("tests.test_telemetry",)


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("OTEL_"):
            monkeypatch.delenv(key)


def test_without_configuration_does_not_import_providers(tmp_path):
    code = """import sys
from airsweeper.cli import main
assert main(["detectors", "--data", sys.argv[1]]) == 0
assert "airsweeper.telemetry" not in sys.modules
assert not any(name.startswith("opentelemetry") for name in sys.modules)
"""
    subprocess.run([sys.executable, "-c", code, str(tmp_path)], timeout=30, check=True)


def test_command_error_without_arguments_or_message(tmp_path, monkeypatch):
    spans = InMemorySpanExporter()
    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", lambda **kwargs: spans)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://localhost:1/v1/traces")
    private = tmp_path / "never-export-this"
    assert cli.main(["plan", "--config", str(private)]) == cli.USAGE
    sent = spans.get_finished_spans()
    (command,) = [span for span in sent if span.name == "command"]
    assert not command.status.is_ok
    assert len([e for span in sent for e in span.events if e.name == "exception"]) == 1
    assert all(private.name not in span.to_json() for span in sent)


def _analyse(folder):
    folder.make()
    record(folder.recordings, [Placement(generators()["m17"], 433_200_000, 25.0)], 2.0)[1].close()
    assert cli.main(["analyse", "--once", "--data", str(folder.root)]) == 0
    catalogue = Catalogue(folder.catalogue)
    try:
        return [
            tuple(row)
            for row in catalogue.rows("SELECT type, certainty FROM observation ORDER BY id")
        ]
    finally:
        catalogue.close()


def test_workers_share_recording_and_leave_results_unchanged(receiver, tmp_path, monkeypatch):
    with monkeypatch.context() as before:
        before.setenv("OTEL_SDK_DISABLED", "true")
        expected = _analyse(Folder(tmp_path / "before"))
    assert not receiver
    assert expected and _analyse(Folder(tmp_path / "after")) == expected
    logs, spans, metrics = signals(receiver)
    (root,) = [s for s in spans if s.name == "command"]
    (recording,) = [s for s in spans if s.name == "recording"]
    workers = [s for s in spans if s.name == "worker"]
    assert recording.parent_span_id == root.span_id
    assert len(workers) == 2
    assert all(s.parent_span_id == recording.span_id for s in workers)
    assert {root.trace_id} == {s.trace_id for s in spans} == {r.trace_id for r in logs}
    assert {s.name for s in spans} >= {"transform", "decode", "verify", "write"}
    assert any(log.body.string_value == "child" for log in logs)
    assert any(
        point.as_int > 0
        and any(
            a.key == "radio.decoder" and a.value.string_value == "m17" for a in point.attributes
        )
        for metric in metrics
        if metric.name == "radio.job.checks"
        for point in metric.sum.data_points
    )


def test_spawned_bench_workers_export_before_exit(receiver):
    with diagnostics.command("bench"):
        done = bench.execute([bench.Task("type", "m17", 25.0, seed) for seed in (4, 7)], jobs=2)
    assert len(done) == 2 and all(item.found for item in done)
    _, spans, _ = signals(receiver)
    (root,) = [s for s in spans if s.name == "command"]
    children = [s for s in spans if s.name == "recording"]
    assert len(children) == 2
    assert all(s.trace_id == root.trace_id and s.parent_span_id == root.span_id for s in children)
