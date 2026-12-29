"""Who moved the key, and when (lane KEY item 8).

`key_moves.json` beside the rotation record holds the last entries: a UTC time, the user NUMBER
(null for a restore at the locked screen, where nobody is signed in) and one word. No path and
no key.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

FILE_NAME = "key_moves.json"
KEPT = 50
ACTIONS = ("set", "moved", "restored")


@dataclass(frozen=True)
class KeyMove:
    at: datetime
    user_number: int | None
    action: str


def read(folder: Path) -> list[KeyMove]:
    """Newest first. A missing or unreadable record is an empty one."""
    try:
        rows = json.loads((Path(folder) / FILE_NAME).read_text(encoding="utf-8"))
        moves = [
            KeyMove(datetime.fromisoformat(row["at"]), row["user_number"], row["action"])
            for row in rows
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [move for move in moves if move.action in ACTIONS]


def record(folder: Path, action: str, user_number: int | None, at: datetime | None = None) -> None:
    """Add one entry and log it. A record that cannot be written never undoes a move."""
    at = datetime.now(UTC) if at is None else at
    who = "nobody signed in" if user_number is None else f"user {user_number}"
    logger.warning("encryption key %s by %s", action, who)
    moves = [KeyMove(at, user_number, action), *read(folder)][:KEPT]
    rows = [
        {"at": m.at.isoformat(), "user_number": m.user_number, "action": m.action} for m in moves
    ]
    target = Path(folder) / FILE_NAME
    temp = target.with_name(f".{FILE_NAME}.tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(rows), encoding="utf-8")
        os.replace(temp, target)
    except OSError as exc:
        logger.error("the key record could not be written (%s)", type(exc).__name__)
