from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


@dataclass
class PersonPan:
    """One person's PAN (Q221: one PAN per person, used in both lists)."""

    id: int | None
    name: str
    pan: str = field(repr=False)  # never in a log line or a traceback
    row_version: int = 1


class PanAction(str, Enum):
    ADDED = "added"
    CHANGED = "changed"
    REVEALED = "revealed"
    REMOVED = "removed"


@dataclass(frozen=True)
class PanEvent:
    """Who did what to which person's PAN, and when. Never the PAN itself."""

    at: datetime
    person_id: int
    action: PanAction
    user_id: str
    # Whose PAN (Q227), so the record still says it after a removal. None on an old record.
    name: str | None = field(default=None, repr=False)
