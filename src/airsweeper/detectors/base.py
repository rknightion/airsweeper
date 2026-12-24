"""What a detector is, what it is given, and the wrapper for outside programs."""

from __future__ import annotations

import resource
import subprocess
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from shutil import which
from typing import Literal, Protocol

import numpy as np
from numpy.typing import NDArray
from scipy import signal

from airsweeper import diagnostics
from airsweeper.channel import Channel
from airsweeper.model import Candidate, Evidence, Fact
from airsweeper.sigmf import Reader
from airsweeper.survey import Survey

OUTPUT_LIMIT = 4_000_000


class ToolError(Exception):
    """An outside program did not finish properly. This never means "nothing heard"."""

    def __init__(self, program: str, reason: str) -> None:
        super().__init__(f"{program}: {reason}")
        self.program = program
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Context:
    centre_hz: int
    rate_hz: int
    seconds: float

    def run_tool(self, argv: Sequence[str], data: bytes, suffix: str, timeout: float) -> bytes:
        return run_tool(argv, data, suffix, timeout)


def run_tool(argv: Sequence[str], data: bytes, suffix: str, timeout: float) -> bytes:
    """Run a program on data. "{input}" in argv stands for the file that holds it.

    Returns at most 4 MB of what it printed. Nothing it prints is ever logged, because it may hold messages.
    """
    program = argv[0]
    if which(program) is None:
        diagnostics.log("skip", "MissingTool")
        raise ToolError(program, "missing")
    with tempfile.TemporaryDirectory(prefix="airsweeper-") as folder:
        source = Path(folder) / f"input{suffix}"
        source.write_bytes(data)
        output = Path(folder) / "output"

        def limits() -> None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (OUTPUT_LIMIT, OUTPUT_LIMIT))
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

        with output.open("wb") as out:
            try:
                done = subprocess.run(
                    # Without the folder: rtl_433 also reads a rate or a format out of its random name.
                    [source.name if part == "{input}" else part for part in argv],
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                    cwd=folder,
                    check=False,
                    preexec_fn=limits,
                )
            except subprocess.TimeoutExpired as error:
                raise ToolError(program, "timeout") from error
        diagnostics.log("child", code=done.returncode)
        if done.returncode < 0:
            raise ToolError(program, "crash")
        if done.returncode > 0:
            raise ToolError(program, f"exit {done.returncode}")
        return output.read_bytes()


class SliceSubject:
    """The whole slice, for detectors of wide signals and of patterns across many candidates."""

    def __init__(self, survey: Survey, candidates: tuple[Candidate, ...], reader: Reader) -> None:
        self.survey = survey
        self.candidates = candidates
        self._reader = reader

    def read(self, start_s: float, seconds: float) -> NDArray[np.complex64]:
        rate = self.survey.rate_hz
        return self._reader.read(round(start_s * rate), round(seconds * rate))

    def tune(
        self, centre_hz: float, width_hz: float, start_s: float, seconds: float, rate_hz: float
    ) -> NDArray[np.complex64]:
        """Move centre_hz to 0, keep width_hz and change the rate. Meant for a second or so."""
        iq = self.read(start_s, seconds)
        rate = self.survey.rate_hz
        n = np.arange(iq.size, dtype=np.float64)
        turns = (centre_hz - self.survey.centre_hz) / rate * n
        iq = iq * np.exp(-2j * np.pi * (turns % 1.0)).astype(np.complex64)
        if width_hz < 0.95 * rate:
            taps = signal.firwin(255, width_hz / 2, fs=rate).astype(np.float32)
            iq = signal.oaconvolve(iq, taps, mode="same")
        if rate_hz != rate:
            divisor = int(np.gcd(round(rate_hz), rate))
            iq = signal.resample_poly(iq, round(rate_hz) // divisor, rate // divisor)
        return iq.astype(np.complex64)


class ChannelDetector(Protocol):
    name: str
    version: int
    scope: Literal["channel"]
    types: tuple[str, ...]
    needs: tuple[str, ...]
    facts: Mapping[str, Fact]

    def wants(self, candidate: Candidate) -> bool: ...

    def examine(self, subject: Channel, context: Context) -> Iterable[Evidence]: ...


class SliceDetector(Protocol):
    name: str
    version: int
    scope: Literal["slice"]
    types: tuple[str, ...]
    needs: tuple[str, ...]
    facts: Mapping[str, Fact]

    def wants(self, candidate: Candidate) -> bool: ...

    def examine(self, subject: SliceSubject, context: Context) -> Iterable[Evidence]: ...


type Detector = ChannelDetector | SliceDetector
