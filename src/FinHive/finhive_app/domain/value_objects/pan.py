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
    """What every screen shows until the owner asks for it: the first three and the last two."""
    return f"{pan[:3]}xxxxx{pan[-2:]}"
