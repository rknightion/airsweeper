"""Byte-oriented Reed-Solomon codes with consecutive roots for aviation and packet radio."""

from __future__ import annotations


class ReedSolomon:
    def __init__(self, primitive: int, first_root: int) -> None:
        exp, log = [1] * 512, [0] * 256
        for power in range(1, 512):
            value = exp[power - 1] << 1
            exp[power] = value ^ primitive if value & 0x100 else value
        for power in range(255):
            log[exp[power]] = power
        self.exp, self.log = exp, log
        self.first_root = first_root

    def _mul(self, a: int, b: int) -> int:
        return self.exp[self.log[a] + self.log[b]] if a and b else 0

    def _at(self, poly: list[int], power: int) -> int:
        """The value of a polynomial, lowest term first, at a power of the field's generator."""
        total = 0
        for i, c in enumerate(poly):
            if c:
                total ^= self.exp[(self.log[c] + i * power) % 255]
        return total

    def correct(self, block: bytes, checks: int, lost: tuple[int, ...] = ()) -> bytes | None:
        """The block with its errors put right, or None. lost lists places known to be wrong."""
        word = list(block)
        size = len(word)

        def syndromes() -> list[int]:
            backwards = word[::-1]
            return [self._at(backwards, self.first_root + i) for i in range(checks)]

        found = syndromes()
        if not any(found):
            return bytes(word)
        locator = [1]
        for place in lost:
            root = self.exp[size - 1 - place]
            locator = [
                a ^ self._mul(root, b) for a, b in zip([*locator, 0], [0, *locator], strict=True)
            ]
        before, length = list(locator), len(lost)
        for step in range(len(lost), checks):  # Berlekamp and Massey, started from the lost places
            gap = 0
            for i, c in enumerate(locator):
                if i <= step:
                    gap ^= self._mul(c, found[step - i])
            before = [0, *before]
            if not gap:
                continue
            wide = max(len(locator), len(before))
            old = locator + [0] * (wide - len(locator))
            new = [
                a ^ self._mul(gap, b)
                for a, b in zip(old, before + [0] * (wide - len(before)), strict=True)
            ]
            if 2 * length <= step + len(lost):
                length = step + 1 + len(lost) - length
                inverse = self.exp[255 - self.log[gap]]
                before = [self._mul(inverse, c) for c in locator]
            locator = new
        while len(locator) > 1 and not locator[-1]:
            locator.pop()
        errors = len(locator) - 1
        if 2 * errors - len(lost) > checks:
            return None
        places = [p for p in range(size) if not self._at(locator, 255 - (size - 1 - p))]
        if len(places) != errors:
            return None
        value = [0] * checks
        for i, a in enumerate(found):
            for j, b in enumerate(locator):
                if i + j < checks:
                    value[i + j] ^= self._mul(a, b)
        slope = [c if i % 2 == 0 else 0 for i, c in enumerate(locator[1:])]
        for place in places:
            power = size - 1 - place
            below = self._at(slope, 255 - power)
            if not below:
                return None
            above = self._mul(
                self._at(value, 255 - power), self.exp[(power * (1 - self.first_root)) % 255]
            )
            word[place] ^= self._mul(above, self.exp[255 - self.log[below]])
        return None if any(syndromes()) else bytes(word)
