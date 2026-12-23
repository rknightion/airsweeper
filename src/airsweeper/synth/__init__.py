"""Signal generators. Every module here may list generators in a tuple named GENERATORS."""

from __future__ import annotations

import importlib
import pkgutil
from functools import cache

from airsweeper.synth.base import Generator


@cache
def generators() -> dict[str, Generator]:
    found: dict[str, Generator] = {}
    for module in pkgutil.iter_modules(__path__, f"{__name__}."):
        for generator in getattr(importlib.import_module(module.name), "GENERATORS", ()):
            if generator.type in found:
                raise ValueError(f"two generators for {generator.type}")
            found[generator.type] = generator
    return found
