"""Optional CPU pass with a local Parakeet TDT export for short English transmissions."""

import importlib
import math
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly


@dataclass(frozen=True)
class Parakeet:
    """Run the same weights twice at slightly different speeds. No GPU or model downloads."""

    directory: str
    version: str
    model = "parakeet-tdt"
    verifier = "parakeet-tdt-speed"
    verifier_version = "1"

    def __post_init__(self):
        if (
            not isinstance(self.directory, str)
            or not self.directory
            or not isinstance(self.version, str)
            or not self.version
        ):
            raise ValueError

    @cached_property
    def recognizer(self):
        so = importlib.import_module("sherpa_onnx")
        folder = Path(self.directory)
        return so.OfflineRecognizer.from_transducer(
            encoder=str(folder / "encoder.int8.onnx"),
            decoder=str(folder / "decoder.int8.onnx"),
            joiner=str(folder / "joiner.int8.onnx"),
            tokens=str(folder / "tokens.txt"),
            model_type="nemo_transducer",
            provider="cpu",
            num_threads=2,
        )

    def _decode(self, samples):
        stream = self.recognizer.create_stream()
        stream.accept_waveform(16000, samples)
        self.recognizer.decode_stream(stream)
        return stream.result

    def candidate(self, mp3: bytes):
        from airsweeper.listen_transcribe import _pcm, _words

        samples = _pcm(mp3, 16000).astype(np.float32)
        if len(samples) > 16000 * 30:
            return None
        first = self._decode(samples)
        words = _words(first.text)
        if len(words) < 2 or not first.timestamps or not first.durations:
            return None
        repeat = self._decode(np.pad(resample_poly(samples, 97, 100), (1600, 1600)))
        if words != _words(repeat.text):
            return None
        scores = [*first.ys_log_probs, *repeat.ys_log_probs]
        if (
            not first.ys_log_probs
            or not repeat.ys_log_probs
            or not all(-0.4 <= score <= 0 for score in scores)
        ):
            return None
        end = min(len(samples) / 16000, first.timestamps[-1] + first.durations[-1])
        return {
            "start": max(0.0, first.timestamps[0] - 0.15),
            "end": end,
            "text": first.text.strip(),
        }, math.exp(min(scores))
