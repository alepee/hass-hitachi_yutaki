"""Signed quantities, marked (*1): two's complement, ``0xFFFF`` is -1 (#533)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .protocol import whole


@dataclass(frozen=True)
class Signed:
    """A signed quantity in two's complement; ``0xFFFF`` is -1 (#533)."""

    def decode(self, raw: int) -> int:
        """Return the two's complement value of the word."""
        return raw - 0x10000 if raw > 0x7FFF else raw

    def encode(self, value: Any) -> int:
        """Return the two's complement word for a whole value."""
        raw = whole(value)
        if not -0x8000 <= raw <= 0x7FFF:
            raise ValueError(f"out of signed range: {value!r}")
        return raw & 0xFFFF


SIGNED = Signed()


@dataclass(frozen=True)
class SignedByte:
    """A signed low byte, whether zero-extended or sign-extended (#582)."""

    def decode(self, raw: int) -> int:
        """Interpret bit 7 as the sign, ignoring the upper byte."""
        byte = raw & 0xFF
        return byte - 0x100 if byte > 0x7F else byte

    def encode(self, value: Any) -> int:
        """Write a whole signed byte with the upper byte cleared."""
        raw = whole(value)
        if not -128 <= raw <= 127:
            raise ValueError(f"out of signed byte range: {value!r}")
        return raw & 0xFF


SIGNED_BYTE = SignedByte()
