"""The airsweeper command."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from airsweeper import __version__


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="airsweeper", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.parse_args(argv)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
