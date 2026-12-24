"""RTL-SDR, through the rtl_sdr program.

librtlsdr is under the GPL, so it stays in a process of its own. rtl_sdr does not say how many samples the USB link
lost, so they are counted by the clock. Written from its documentation; not yet tried on a radio.
"""

from __future__ import annotations

import re
import select
import subprocess
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from shutil import which

from airsweeper import diagnostics
from airsweeper.sources.base import SETTLE_S, Capture, Pace, RadioInfo, SourceError, Writer

PROGRAM = "rtl_sdr"
PATIENCE_S = 15.0
# the steps of the R820T and R860 tuners, which nearly all sticks use
GAINS = (
    0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9, 25.4, 28.0, 29.7,
    32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6,
)  # fmt: skip


def serials() -> list[str]:
    """Ask for a radio that cannot exist; the program then lists the ones that do."""
    if which(PROGRAM) is None:
        return []
    try:
        done = subprocess.run(
            [PROGRAM, "-d", "99", "-n", "1", "-"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return []
    diagnostics.log("child", code=done.returncode)
    return re.findall(
        r"^\s*\d+:.*SN:\s*(\S+)\s*$", done.stderr.decode(errors="replace"), re.MULTILINE
    )


class RtlSdr:
    def __init__(self, serial: str = "") -> None:
        if which(PROGRAM) is None:
            raise SourceError("rtl_sdr is not installed")
        self.serial = serial

    def describe(self) -> RadioInfo:
        return RadioInfo(
            "rtlsdr", 24_000_000, 1_766_000_000, (2_400_000, 2_048_000), 0.83, GAINS, "cu8"
        )

    def capture(
        self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path
    ) -> Capture:
        wanted = round(seconds * rate_hz)
        skip = 2 * round(SETTLE_S * rate_hz)
        # the program works in blocks of 16,384 bytes, so ask for a little more than is kept
        count = wanted + skip // 2 + 65_536
        argv = [PROGRAM, "-f", str(centre_hz), "-s", str(rate_hz), "-g", f"{gain:.1f}"]
        argv += ["-n", str(count), *(("-d", self.serial) if self.serial else ()), "-"]
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        assert process.stdout is not None
        limit = time.monotonic() + 1.5 * seconds + PATIENCE_S
        left = 2 * wanted
        first = None
        pace = Pace(rate_hz)
        try:
            with path.open("wb") as out, closing(Writer(out)) as writer:
                while left > 0 and (patience := limit - time.monotonic()) > 0:
                    if writer.problem:
                        break
                    if writer.full():
                        time.sleep(0.01)  # the radio then loses samples, which the clock shows
                        continue
                    # the program can live on without giving samples, and a plain read would then wait for ever
                    if not select.select([process.stdout], [], [], patience)[0]:
                        break
                    data = process.stdout.read(262_144)
                    if not data:
                        break
                    if skip:
                        cut = min(skip, len(data))
                        skip -= cut
                        data = data[cut:]
                    if not data:
                        continue
                    first = first or time.time()
                    data = data[:left]
                    writer.put(data)
                    left -= len(data)
                    pace.add(len(data) // 2)
            elapsed = time.time() - first if first else 0.0
        finally:
            process.kill()
            process.stdout.close()
            diagnostics.log("child", code=process.wait())
        if writer.problem:
            raise writer.problem
        if first is None:
            raise SourceError("rtl_sdr gave no samples; is another program using the radio?")
        start = datetime.fromtimestamp(first, UTC)
        dropped, gaps = pace.finish()
        return Capture((2 * wanted - left) // 2, dropped, start, elapsed, gaps)

    def close(self) -> None:
        pass
