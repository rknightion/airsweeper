"""Offline English calls with a local GPU decoder and independent CPU verification."""

import json
import subprocess
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

from airsweeper import diagnostics
from airsweeper.listen_parakeet import Parakeet


@dataclass(frozen=True)
class Cohere:
    python: str
    directory: str
    version: str
    parakeet: str
    verifier_version: str
    minimum: float | None = None
    batch_size: int = 16
    model = "cohere-transcribe-2"
    verifier = "parakeet-tdt"

    def __post_init__(self):
        if not all(
            isinstance(x, str) and x.strip()
            for x in (
                self.python,
                self.directory,
                self.version,
                self.parakeet,
                self.verifier_version,
            )
        ):
            raise ValueError
        if type(self.batch_size) is not int or not 1 <= self.batch_size <= 32:
            raise ValueError
        if self.minimum is not None and (
            isinstance(self.minimum, bool) or not 0 < self.minimum <= 1
        ):
            raise ValueError

    @cached_property
    def second(self):
        return Parakeet(self.parakeet, self.verifier_version)

    def decode(self, samples):
        return decode_batch(self.python, self.directory, samples, len(samples))

    def decide(self, audio, first, repeat, verifier):
        from airsweeper.listen_transcribe import _plausible, _words

        segment = dict(first)
        text = segment["text"]
        words = _words(text)
        start, end = segment["start"], segment["end"]
        scores = [first["confidence"], repeat["confidence"]]
        if (
            not all(0 <= x <= 1 for x in scores)
            or not 0 <= start <= end <= len(audio) / 8000 + 0.01
        ):
            raise ValueError
        trust = min(scores)
        segment["confidence"] = trust
        if words != _words(verifier):
            segment["verifier_text"] = verifier
            return "uncertain", None, "en", json.dumps([segment]), 0.0
        if (
            self.minimum is None
            or trust < self.minimum
            or start >= end
            or len(words) < 2
            or words != _words(repeat["text"])
            or not _plausible(text, start, end, audio)
        ):
            return "speech_not_understood", None, None, "[]", 0.0
        return "transcribed", text, "en", json.dumps([segment]), trust

    def read(self, rows, lock):
        from airsweeper.listen_transcribe import _heard, _pcm

        pending = []
        for row in rows:
            try:
                mp3 = Path(row["mp3"]).read_bytes()
            except FileNotFoundError:
                yield row, "missing_audio"
                continue
            except OSError, ValueError:
                yield row, "unreadable_audio"
                continue
            try:
                audio = _pcm(mp3)
                if not _heard(audio):
                    yield row, ("no_speech", None, None, "[]", 0.0)
                elif len(audio) > 30 * 8000:
                    yield row, ("speech_not_understood", None, None, "[]", 0.0)
                else:
                    pending.append((row, audio, _pcm(mp3, 16000).astype(np.float32)))
            except subprocess.CalledProcessError, ValueError:
                yield row, "invalid_audio"
            except subprocess.TimeoutExpired:
                yield row, "timeout"
        if not pending:
            return
        yield from self._batch(pending, lock)

    def _batch(self, pending, lock):
        from airsweeper.listen_transcribe import _gpu

        samples = [x for _, _, x in pending]
        repeats = [np.pad(resample_poly(x, 97, 100), (1600, 1600)) for x in samples]
        # Resource contention before starting the worker defers the queue. Once
        # started, isolate a recording that breaks a batch from healthy neighbours.
        results = None
        failure = None
        with _gpu(lock):
            try:
                results = self.decode(samples + repeats)
            except BlockingIOError:
                failure = None
            except subprocess.TimeoutExpired:
                failure = "timeout"
            except ValueError, TypeError:
                failure = "invalid_response"
        if results is None:
            if len(pending) == 1:
                yield pending[0][0], failure
            else:
                mid = len(pending) // 2
                yield from self._batch(pending[:mid], lock)
                yield from self._batch(pending[mid:], lock)
            return
        for i, (row, audio, x) in enumerate(pending):
            try:
                verifier = self.second._decode(x).text.strip()
                yield row, self.decide(audio, results[i], results[i + len(samples)], verifier)
            except ValueError, KeyError, TypeError, OverflowError, AttributeError:
                yield row, "invalid_response"


def decode_batch(python, directory, samples, microbatch=6):
    """Run a single offline worker for an ordered list of mono 16 kHz clips."""
    payload = (json.dumps(list(map(len, samples))) + "\n").encode() + np.concatenate(
        samples
    ).astype("<f4").tobytes()
    result = diagnostics.run_program(
        [
            python,
            "-I",
            str(Path(__file__).with_name("cohere_batch.py")),
            directory,
            str(microbatch),
        ],
        input=payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=240,
    )
    if result.returncode == 75:
        raise BlockingIOError
    if result.returncode == 65:
        raise ValueError
    result.check_returncode()
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or len(rows) != len(samples):
        raise ValueError
    return rows
