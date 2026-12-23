"""What a message says never leaves a detector by default, for every generator that says something."""

from __future__ import annotations

import re

import pytest

from airsweeper.synth import generators
from airsweeper.trial import one

SPEAKING = sorted(name for name, g in generators().items() if g.markers)


def test_there_is_something_to_check() -> None:
    assert len(SPEAKING) > 20


@pytest.mark.parametrize("type_id", SPEAKING)
def test_no_part_of_a_message_is_kept(type_id: str) -> None:
    _, everything = one(type_id, 25.0, seed=1)
    kept = [
        str(value)
        for o in everything
        for f in o.findings
        if (e := f.evidence)
        for value in (*e.facts.values(), *e.content)
    ]
    for marker in generators()[type_id].markers:
        # a short marker may turn up inside a measured number by chance
        assert not any(re.search(rf"(?<!\w){re.escape(marker)}(?!\w)", text) for text in kept)
