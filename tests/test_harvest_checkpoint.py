"""Check sample identity through the durable harvest journal."""

import hashlib
from types import SimpleNamespace

import numpy as np
import pytest

from airsweeper import listen_sensors
from airsweeper.channel import Channel
from airsweeper.harvest import checkpoint, decode, parse
from airsweeper.model import Candidate, Span
from airsweeper.synth.scene import mix, write_scene


@pytest.fixture
def bank(tmp_path):
    centre, rate = 200_000_000, 480_000
    iq = mix([], centre, rate, 0.2, np.random.default_rng(7))
    meta = write_scene(tmp_path, "bank", iq, centre, rate)
    plan = parse([f"{centre + i}:60000:packet-sensor-rtl433" for i in (-100_000, 100_000)])
    return decode.Work(
        tmp_path / "bank.sigmf-meta", meta, plan, 0, False, tmp_path, True, checkpoint=True
    )


@pytest.mark.parametrize("workers", [1, 2])
def test_shared_samples_are_hashed_once_when_resuming(bank, monkeypatch, workers):
    updates = []

    class Hash:
        def __init__(self, initial):
            self.digest = hashlib.sha256(initial)
            self.sizes = []

        def update(self, sample_bytes):
            self.sizes.append(sample_bytes.nbytes)
            self.digest.update(sample_bytes)

        def hexdigest(self):
            if self.sizes:
                updates.append(self.sizes)
            return self.digest.hexdigest()

    sizes = []

    def packet(iq, rate, model):
        sizes.append(iq.nbytes)
        yield 0.01, "CRC", {"value": 123}

    monkeypatch.setenv("AIRSWEEPER_SENSOR_WORKERS", str(workers))
    monkeypatch.setattr(checkpoint, "hashlib", SimpleNamespace(sha256=Hash))
    monkeypatch.setattr(listen_sensors, "external", packet)
    before = decode.scan(bank, None)
    rows, errors, *_ = before
    assert not errors
    assert [row.output[0][1]["decoded"] for row in rows.values()] == [
        {"value": 123},
        {"value": 123},
    ]
    assert len(sizes) == 2

    def unexpected_read(*args):
        pytest.fail("packet reader ran on a checkpoint hit")

    monkeypatch.setattr(listen_sensors, "external", unexpected_read)
    assert decode.scan(bank, None) == before
    assert sorted(updates) == sorted([[size] for size in sizes] * 2), (
        "no-lookahead IQ must be hashed once per window"
    )


def test_sample_identity_separates_core_guard_and_shared_context(bank):
    centre, rate = bank.meta.centre_hz, bank.meta.rate_hz
    times = (Span(0, 0.02),)
    candidate = Candidate(-1, centre - 30_000, centre + 30_000, centre, 0, 0, 0, times)
    samples = mix([], centre, rate, 0.04, np.random.default_rng(11))
    core = Channel(candidate, rate, samples[: samples.size // 2].copy(), times, 1)
    extra = Channel(candidate, rate, samples, (Span(0, 0.04),), 1)
    copy = Channel(candidate, rate, core.iq.copy(), times, 1)
    alias = Channel(candidate, rate, core.iq, times, 1)
    mode = ("packet", "packet-sensor-rtl433", True)

    def read(value, context=None):
        answer = ([("observations", {"decoded": {"value": value}})], None)
        assert checkpoint.capture(core, mode, lambda: answer, extra=context) == answer

    with checkpoint.staging(bank):
        read(1)
        # A distinct copy also stands in for the old shared-buffer key.
        read(2, copy)
        read(3, alias)
        read(4, extra)
        extra.iq[-1] *= -1
        read(5, extra)
        core.iq[0] *= -1
        read(6, extra)
