"""Request body of AF4, `POST /api/agent/turns/{turn_id}/feedback` (wave 3, lane W-F; Q40).

The note is free text from a person and may name a borrower or an amount. A 422 never echoes
it (`errors.py` keeps the field location and the error type only).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from loan_manager.application.interfaces.turn_feedback import MAX_NOTE_CHARS, Rating


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: Rating
    note: str | None = Field(
        default=None,
        max_length=MAX_NOTE_CHARS,
        description=(
            "What was missing. Only with a thumbs down (a thumbs up with a note is 422); "
            "at most 1,000 characters."
        ),
    )
