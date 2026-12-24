"""airsweeper: sweep radio spectrum, keep the samples, name the signals."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("airsweeper")
except PackageNotFoundError:
    __version__ = "0.3.1"
