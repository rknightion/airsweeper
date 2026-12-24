"""Synthetic keying envelopes with explicit reference timing."""

import numpy as np


def train(unit: float, rate: int, *, remote: bool = False, repeats: int = 3):
    pairs = (
        [(1, 3), (3, 1)] * 12 + [(1, 31)]
        if remote
        else [(1, 1), (3, 3), (3, 1), (1, 1), (1, 1), (1, 7)]
    )
    lengths = [round(unit * rate * t) for pair in pairs * repeats for t in pair]
    return np.repeat([0.0] + [1.0, 0.0] * (len(lengths) // 2) + [1.0], [20, *lengths, 20])
