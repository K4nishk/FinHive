"""The owner's security record (Q246): who signed in, who failed to, what left FinHive, and what
happened to the key. A time, one word and a user id. Never a name, an amount, an email, an address
or a value.

It lives in the ledger, so somebody who controls the PC can change it: it helps the owner to
notice, and it is not proof.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from finhive_app.infrastructure.database.models import SecurityEventModel

logger = logging.getLogger(__name__)

SIGNED_IN = "signed_in"
SIGN_IN_FAILED = "sign_in_failed"
SIGN_IN_BLOCKED = "sign_in_blocked"
SECURITIES_EXPORTED = "securities_exported"
DEPOSITS_EXPORTED = "deposits_exported"
PAN_SHOWN = "pan_shown"
PASSWORD_CHANGED = "password_changed"  # noqa: S105 - a word in the record
TEAM_CHANGED = "team_changed"
KEY_BACKUP = "key_backup"
KEY_MOVED = "key_moved"
KEY_REPLACED = "key_replaced"
ASK_KEY_CHANGED = "ask_key_changed"
LOCKED_DOWN = "locked_down"
ACTIONS = (
    SIGNED_IN, SIGN_IN_FAILED, SIGN_IN_BLOCKED, SECURITIES_EXPORTED, DEPOSITS_EXPORTED, PAN_SHOWN,
    PASSWORD_CHANGED, TEAM_CHANGED, KEY_BACKUP, KEY_MOVED, KEY_REPLACED, ASK_KEY_CHANGED,
    LOCKED_DOWN,
)

KEPT = 2000
SHOWN = 200


@dataclass(frozen=True)
class SecurityEvent:
    at: datetime  # UTC
    action: str
    user_id: str | None


@dataclass(frozen=True)
class SecurityRecord:
    events: list[SecurityEvent]
    since: datetime | None  # the reader's sign-in before this one
    to_check: int  # failed sign-ins, and what others did, since then


def _row(row: SecurityEventModel) -> SecurityEvent:
    return SecurityEvent(row.at.replace(tzinfo=UTC), row.action, row.user_id)


class SecurityLog:
    def __init__(self, sessions: Callable[[], Session]) -> None:
        self._sessions = sessions

    def record(self, action: str, user_id: str | None) -> None:
        now = datetime.now(UTC).replace(tzinfo=None)
        with self._sessions() as session:
            row = SecurityEventModel(at=now, action=action, user_id=user_id)
            session.add(row)
            session.flush()
            session.execute(
                delete(SecurityEventModel).where(SecurityEventModel.id <= row.id - KEPT)
            )
            session.commit()

    def read(self, user_id: str) -> SecurityRecord:
        event = SecurityEventModel
        with self._sessions() as session:
            rows = session.scalars(select(event).order_by(event.id.desc()).limit(SHOWN)).all()
            sign_ins = session.scalars(
                select(event)
                .where(event.action == SIGNED_IN, event.user_id == user_id)
                .order_by(event.id.desc())
                .limit(2)
            ).all()
            before = sign_ins[1] if len(sign_ins) == 2 else None
            to_check = 0
            if before is not None:
                others = or_(event.user_id.is_(None), event.user_id != user_id)
                failed = event.action.in_((SIGN_IN_FAILED, SIGN_IN_BLOCKED))
                to_check = session.scalar(
                    select(func.count())
                    .select_from(event)
                    .where(event.id > before.id, event.action != SIGNED_IN, or_(failed, others))
                ) or 0
            return SecurityRecord(
                [_row(r) for r in rows], _row(before).at if before else None, to_check
            )


def note(container: Any, action: str, user_id: str | None) -> None:
    """Record one event. Never raises: the record must not stop the work it is about."""
    try:
        container.security_log().record(action, user_id)
    except Exception as exc:  # noqa: BLE001 - the type only goes to the log
        logger.warning("security event not recorded (%s)", type(exc).__name__)
