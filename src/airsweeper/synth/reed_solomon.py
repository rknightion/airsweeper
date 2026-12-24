"""Byte-oriented Reed-Solomon codes with consecutive roots for aviation and packet radio."""

from __future__ import annotations


class Encoder:
    def __init__(self, primitive: int, first_root: int) -> None:
        exp, log = [0] * 510, [0] * 256
        value = 1
        for power in range(255):
            exp[power] = exp[power + 255] = value
            log[value] = power
            value <<= 1
            if value & 0x100:
                value ^= primitive
        self.exp, self.log = exp, log
        self.first_root = first_root

    def _times(self, a: int, b: int) -> int:
        return self.exp[self.log[a] + self.log[b]] if a and b else 0

    def parity(self, data: bytes, count: int) -> bytes:
        """Parity of a systematic code with consecutive roots."""
        generator = [1]
        for root in range(self.first_root, self.first_root + count):
            longer = [*generator, 0]
            for i, value in enumerate(generator):
                longer[i + 1] ^= self._times(value, self.exp[root])
            generator = longer
        rest = [0] * count
        for byte in data:
            lead = byte ^ rest[0]
            rest = [*rest[1:], 0]
            for i in range(count):
                rest[i] ^= self._times(lead, generator[i + 1])
        return bytes(rest)
