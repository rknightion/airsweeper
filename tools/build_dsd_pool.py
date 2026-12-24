"""Relink a local DSD-FME Unix Makefiles build without changing its object files."""

import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def build(
    directory: Path, output: Path, extra: list[str] | None = None, *, pool: bool = True
) -> None:
    command = directory / "CMakeFiles/dsd-fme.dir/link.txt"
    link = shlex.split(command.read_text())
    link = [arg for arg in link if not arg.startswith("-Wl,--dependency-file=")]
    [main] = [arg for arg in link if arg.endswith("/dsd_main.c.o")]
    with TemporaryDirectory(dir=output.parent) as scratch:
        core = Path(scratch) / "core.o"
        launcher = Path(scratch) / "launcher.o"
        binary = Path(scratch) / "dsd-pool"
        if pool:
            subprocess.run(
                ["objcopy", "--redefine-sym", "main=dsd_core_main", main, core],
                cwd=directory,
                check=True,
            )
            subprocess.run(
                [
                    "c++",
                    "-std=c++17",
                    "-O2",
                    "-c",
                    Path(__file__).with_name("dsd-pool.cpp"),
                    "-o",
                    launcher,
                ],
                check=True,
            )
            link[link.index(main)] = str(core)
            link.append(str(launcher))
        link[link.index("-o") + 1] = str(binary)
        subprocess.run([*link, *(extra or [])], cwd=directory, check=True)
        output.hardlink_to(binary)


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).absolute())
