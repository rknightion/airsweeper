"""Detectors. Every module here may list detectors in a tuple named DETECTORS."""

from __future__ import annotations

import importlib
import pkgutil
from functools import cache
from shutil import which

from airsweeper.detectors.base import Detector


@cache
def detectors() -> tuple[Detector, ...]:
    found: dict[str, Detector] = {}
    for module in pkgutil.iter_modules(__path__, f"{__name__}."):
        for detector in getattr(importlib.import_module(module.name), "DETECTORS", ()):
            if detector.name in found:
                raise ValueError(f"two detectors are called {detector.name}")
            found[detector.name] = detector
    return tuple(found.values())


def missing_programs(detector: Detector) -> list[str]:
    return [program for program in detector.needs if which(program) is None]
