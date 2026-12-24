"""Optional whole-band energy observer for raw harvest jobs."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from airsweeper.burst_scan import Scanner
from airsweeper.sigmf import Meta, RecordingError

from .stream import IQ


@dataclass(frozen=True)
class BurstPass:
    """Use as Work.observer. Supply a spawn-safe batch sink.

    Each batch has the scan_batches layout. The last argument is the final
    source sample count on successful EOF only. Keep output private and
    incomplete until then. No callbacks are made for saved-cut replay.
    """

    sink: Callable[[Path, Meta, NDArray[np.float64], int | None], None]

    backend: Callable[[], Any] | None = None

    @contextmanager
    def __call__(self, path: Path, meta: Meta) -> Generator[Callable[[IQ], None]]:
        scanner = Scanner(meta.rate_hz, xp=self.backend() if self.backend else np)
        count = 0

        def take(block: IQ) -> None:
            nonlocal count
            for batch in scanner.feed(block):
                self.sink(path, meta, batch, None)
            count += len(block)

        yield take
        if meta.samples and count != meta.samples:
            raise RecordingError("burst scan did not reach the end of the capture")
        self.sink(path, meta, scanner.finish(), count)
