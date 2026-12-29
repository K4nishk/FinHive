"""A PAN (Permanent Account Number): 5 letters, 4 digits, 1 letter (Q215).
No error here ever holds the text it was given."""

from __future__ import annotations

import re

_PAN = re.compile(r"[A-Z]{5}[0-9]{4}[A-Z]")


def parse_pan(text: str | None) -> str | None:
    """The PAN in capitals without spaces, or None when it is not one."""
    value = "".join((text or "").split()).upper()
    return value if _PAN.fullmatch(value) else None


def mask_pan(pan: str) -> str:
    """What everybody sees until the owner or a bookkeeper asks for it: the last two (Q237)."""
    return "x" * (len(pan) - 2) + pan[-2:]
