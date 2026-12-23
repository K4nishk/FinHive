"""Wave 3, lane W-F (Q40): the thumbs and the note on `agent_turns`, and the monthly read.

A turn is "yours" when the recorder stored your user id as `asked_by` inside the encrypted
trace blob (`sqlalchemy_turn_recorder._trace_json`). That keeps the owner out of any plaintext
column and needed no schema change. A turn recorded before `asked_by` existed has none, so
nobody can rate it through here: ownership cannot be shown, and the safe answer is "no".

The note goes to `agent_turns.feedback_note_ct` (Alembic 0006), encrypted like the question.
Nothing here logs the note, the question or the answer; an error carries its class name only
(the caller's rule), and this module raises none of its own.

Its own session, like the recorder: a thumbs is not part of any security or report transaction.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from loan_manager.application.agent.trace import TurnOutcome
from loan_manager.application.interfaces.turn_feedback import FeedbackItem, Rating
from loan_manager.infrastructure.database.models import AgentTurnModel

_IDS_PER_QUERY = 500  # well under SQLite's bound-variable limit

# What the review shows. `eval_scores` is not in it: the review never prints a score, so
# reading the row must not decrypt them (S3).
_REVIEW_COLUMNS = (
    AgentTurnModel.id,
    AgentTurnModel.created_at,
    AgentTurnModel.feedback,
    AgentTurnModel.user_message,
    AgentTurnModel.react_trace,  # the answer lives in it
    AgentTurnModel.feedback_note,
    AgentTurnModel.model,
    AgentTurnModel.prompt_version,
    AgentTurnModel.outcome,
)
# What a draft case needs: the question, the note, the rating and the date. Not the trace
# (the answer is never used) and not the scores.
_DRAFT_COLUMNS = tuple(c for c in _REVIEW_COLUMNS if c is not AgentTurnModel.react_trace)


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
            if row.outcome != TurnOutcome.ANSWERED.value:
                return False  # S2: only an answer can be rated; the same "no" as the rest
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
                .options(load_only(*_REVIEW_COLUMNS))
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

    def rated_by_ids(self, turn_ids: Sequence[str]) -> Sequence[FeedbackItem]:
        """The rated turns among `turn_ids`, for drafting eval cases. `answer` is left empty:
        a draft needs the question and the note, so the trace is never read or decrypted."""
        wanted = list(dict.fromkeys(turn_ids))
        session = self._session_factory()
        try:
            rows = []
            for start in range(0, len(wanted), _IDS_PER_QUERY):
                rows += session.scalars(
                    select(AgentTurnModel)
                    .options(load_only(*_DRAFT_COLUMNS))
                    .where(
                        AgentTurnModel.id.in_(wanted[start : start + _IDS_PER_QUERY]),
                        AgentTurnModel.feedback.is_not(None),
                    )
                ).all()
            return [
                FeedbackItem(
                    turn_id=row.id,
                    created_at=row.created_at,
                    rating=Rating(row.feedback),
                    question=row.user_message,
                    answer="",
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
