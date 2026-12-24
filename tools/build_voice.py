"""Build separate Linux decoder executables, retaining FME's original channel decoder."""

import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from build_dsd_pool import build

WRAP = (
    "sf_open",
    "sf_write_short",
    "sf_close",
    "mbe_initMbeParms",
    "mbe_processAmbe2400Dataf",
    "mbe_processAmbe2450Dataf",
    "mbe_processImbe4400Dataf",
    "mbe_processAmbe3600x2400Framef",
    "mbe_processAmbe3600x2450Framef",
)


def main(directory: Path, prefix: Path, output: Path) -> None:
    output.mkdir(mode=0o700)
    with TemporaryDirectory(dir=output) as tmp:
        root = Path(tmp)
        archive = prefix / "lib/libmbe-neo.a"
        # Both libraries export the same names with incompatible signatures.
        # Rename the private copy and its one caller, never the FME objects.
        symbols = subprocess.check_output(
            ["nm", "-g", "--defined-only", archive], text=True
        ).splitlines()
        names = {
            line.split()[-1] for line in symbols if line and line.split()[-1].startswith("mbe_")
        }
        mapping = root / "names"
        mapping.write_text("".join(f"{n} neo_{n}\n" for n in sorted(names)))
        neo = root / "neo.o"
        fme = root / "fme.o"
        flags = directory / "CMakeFiles/dsd-fme.dir/flags.make"
        includes = next(
            line for line in flags.read_text().splitlines() if line.startswith("C_INCLUDES =")
        )
        for obj, args in [
            (neo, ["-I", str(prefix / "include")]),
            (fme, shlex.split(includes.split("=", 1)[1])),
        ]:
            source = Path(__file__).with_name(obj.stem + ".c").resolve()
            subprocess.run(["cc", "-O2", "-c", *args, source, "-o", obj], check=True, cwd=directory)
        private = root / "neo.a"
        for src, dest in [(neo, neo), (archive, private)]:
            subprocess.run(["objcopy", f"--redefine-syms={mapping}", src, dest], check=True)
        extra = [str(fme), str(neo), str(private), *(f"-Wl,--wrap={name}" for name in WRAP)]
        build(directory, output / "dsd-fme-neo", extra, pool=False)
        build(directory, output / "dsd-pool", extra)


if __name__ == "__main__":
    main(*(Path(arg).resolve() for arg in sys.argv[1:]))
