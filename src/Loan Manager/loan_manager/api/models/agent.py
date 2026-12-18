"""Bodies of `/api/agent`: the thumbs of AF4 (wave 3, lane W-F; Q40) and Ask FinHive's own
turn (lane ASK-WEB; Q197).

The note and the question are free text from a person and may name a borrower or an amount. A 422
never echoes them (`errors.py` keeps the field location and the error type only).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from loan_manager.api.models.reports import ApprovalResponse
from loan_manager.application.agent.graph.turn_graph import MAX_PROMPT_CHARS
from loan_manager.application.agent.trace import TurnOutcome
from loan_manager.application.interfaces.turn_feedback import MAX_NOTE_CHARS, Rating


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(
        min_length=1,
        max_length=MAX_PROMPT_CHARS,
        description="The question or task, in the person's own words (at most 2,000 characters).",
    )


class AskResponse(BaseModel):
    """One answered question. `answer` is the model's answer when `outcome` is `answered`, and a
    fixed sentence otherwise (never an exception's text). `proposal` is a change Ask FinHive
    drafted for this question, still PENDING: nothing in the ledger has changed (Q197). It is the
    approval the Approvals tab lists; `can_confirm` says whether the caller's role may confirm it
    (as by hand: Q197a), and `proposal.row_version` is the `If-Match` of the confirm."""

    turn_id: str
    outcome: TurnOutcome
    answer: str
    proposal: ApprovalResponse | None = None
    can_confirm: bool = False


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
