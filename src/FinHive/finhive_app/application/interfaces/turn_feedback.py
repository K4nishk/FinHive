"""Wave 3, lane W-F (decision Q40, KCH-191): the thumbs under an Ask FinHive answer.

`TurnFeedbackStore` is where a rating and its note are kept: the ledger's `agent_turns` row,
next to the question, the answer, the model and the prompt version. The store knows who
asked each turn (`asked_by`, written by the turn recorder) and answers "not yours" and
"not there" the same way, so a turn id cannot be probed (AF4).

NPI: the note is free text from a person and may name a borrower or an amount. An
implementation stores it encrypted, and nothing here logs, counts or raises with it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Protocol

MAX_NOTE_CHARS = 1000  # the "What's missing?" box; the use case and the API both enforce it


class Rating(str, Enum):
    UP = "up"
    DOWN = "down"


@dataclass(frozen=True)
class FeedbackItem:
    """One rated turn, as the monthly review reads it. Every text field here is NPI."""

    turn_id: str
    created_at: datetime
    rating: Rating
    question: str
    answer: str
    note: str | None
    model: str | None
    prompt_version: str
    outcome: str


class TurnFeedbackStore(Protocol):
    def rate(self, turn_id: str, asked_by: str, rating: Rating, note: str | None) -> bool:
        """Set the rating (and the note, or clear it) on the turn `asked_by` asked.

        False when there is no such turn OR it was asked by someone else (or by nobody the
        recorder knew): the caller cannot tell the two apart, on purpose."""
        ...

    def rated_between(self, start: datetime, end: datetime) -> Sequence[FeedbackItem]:
        """Rated turns made in [start, end), oldest first (UTC wall clock, like `created_at`)."""
        ...

    def rated_by_ids(self, turn_ids: Sequence[str]) -> Sequence[FeedbackItem]:
        """The rated turns among `turn_ids` (unknown and unrated ids are left out), with the
        question and the note but NOT the answer (`answer` is empty): it is what a draft eval
        case needs, and it keeps the rest of the month encrypted."""
        ...
