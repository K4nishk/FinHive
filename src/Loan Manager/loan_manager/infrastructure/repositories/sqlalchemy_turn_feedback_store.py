"""Wave 3, lane W-F (Q40): the thumbs and the note on `agent_turns`, and the monthly read.

A turn is "yours" when the recorder stored your user id as `asked_by` inside the encrypted
trace blob (`sqlalchemy_turn_recorder._trace_json`). That keeps the owner out of any plaintext
column and needed no schema change. A turn recorded before `asked_by` existed has none, so
nobody can rate it through here: ownership cannot be shown, and the safe answer is "no".

The note goes to `agent_turns.feedback_note_ct` (Alembic 0006), encrypted like the question.
Nothing here logs the note, the question or the answer; an error carries its class name only
(the caller's rule), and this module raises none of its own.

Its own session, like the recorder: a thumbs is not part of any loan or report transaction.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_manager.application.interfaces.turn_feedback import FeedbackItem, Rating
from loan_manager.infrastructure.database.models import AgentTurnModel


def _final_text(trace: Any) -> str:
    """The text of the turn's FINAL event: the answer as the person saw it."""
    events = trace.get("events") if isinstance(trace, dict) else None
    for event in reversed(events or ()):
        if isinstance(event, dict) and event.get("kind") == "final":
            text = event.get("text")
            return text if isinstance(text, str) else ""
    return ""


class SqlAlchemyTurnFeedbackStore:
    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def rate(self, turn_id: str, asked_by: str, rating: Rating, note: str | None) -> bool:
        session = self._session_factory()
        try:
            row = session.get(AgentTurnModel, turn_id)
            trace = row.react_trace if row is not None else None
            owner = trace.get("asked_by") if isinstance(trace, dict) else None
            if row is None or not owner or owner != asked_by:
                return False
            row.feedback = rating.value
            row.feedback_note = note if rating is Rating.DOWN else None
            session.commit()
            return True
        except BaseException:
            with contextlib.suppress(Exception):
                session.rollback()
            raise
        finally:
            with contextlib.suppress(Exception):
                session.close()

    def rated_between(self, start: datetime, end: datetime) -> Sequence[FeedbackItem]:
        session = self._session_factory()
        try:
            rows = session.scalars(
                select(AgentTurnModel)
                .where(
                    AgentTurnModel.feedback.is_not(None),
                    AgentTurnModel.created_at >= start,
                    AgentTurnModel.created_at < end,
                )
                .order_by(AgentTurnModel.created_at, AgentTurnModel.id)
            ).all()
            return [
                FeedbackItem(
                    turn_id=row.id,
                    created_at=row.created_at,
                    rating=Rating(row.feedback),
                    question=row.user_message,
                    answer=_final_text(row.react_trace),
                    note=row.feedback_note,
                    model=row.model,
                    prompt_version=row.prompt_version,
                    outcome=row.outcome,
                )
                for row in rows
            ]
        finally:
            with contextlib.suppress(Exception):
                session.close()
