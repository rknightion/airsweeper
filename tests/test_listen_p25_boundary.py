"""Checked P25 call boundaries at the voice decoder input. Signalling only."""

from typing import Literal

import numpy as np
import pytest

from airsweeper.listen import decoder, sync
from airsweeper.listen.bank import RATE
from airsweeper.synth.fourfsk import make_p25_1


class ReaderSpy:
    rate = RATE
    input: Literal["fm", "iq"] = "iq"

    def __init__(self):
        self.inputs = []

    def command(self, mode, path):
        return [mode, str(path)]

    def execute(self, command, folder, seconds):
        self.inputs.append(np.fromfile(folder / command[1], dtype="<c8"))

    def read(self, folder, tx):
        return [], []


@pytest.mark.parametrize("seconds", [2, 2.8])  # Single probe and repeated boundary in the overlap.
@pytest.mark.parametrize("protected_first", [True, False])
def test_only_unknown_call_reaches_reader(tmp_path, seconds, protected_first):
    rng = np.random.default_rng(42)
    protected = make_p25_1(rng, seconds, 0x84)
    partial = make_p25_1(rng, 0.5)
    iq = np.concatenate((protected, partial) if protected_first else (partial, protected))
    reader = ReaderSpy()
    spans = list(sync.transmissions(iq, "p25-1"))
    calls = [call for tx in spans for call in decoder.decode(reader, tmp_path, tx, iq)[0]]
    assert [tx.encrypted for tx in spans] == ([True, None] if protected_first else [None, True])
    assert spans[0].first == 0 and spans[0].stop == spans[1].first and spans[1].stop == len(iq)
    split = len(protected) if protected_first else len(partial)
    # The new clock starts at the first checked sync, within one 180 ms LDU.
    assert split <= spans[1].first < split + 180 * RATE // 1000
    encrypted, unknown = spans if protected_first else reversed(spans)
    (samples,) = reader.inputs
    np.testing.assert_array_equal(samples, iq[unknown.first : unknown.stop])
    assert calls == [
        decoder.Call(
            None, encrypted.onset, (encrypted.stop - encrypted.onset) / RATE, encrypted=True
        )
    ]
