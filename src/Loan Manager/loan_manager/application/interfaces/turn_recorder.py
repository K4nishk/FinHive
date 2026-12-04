"""KCH-239: where a finished agent turn is handed for the audit/replay trail.

`infrastructure/repositories/sqlalchemy_turn_recorder.py`'s
`SqlAlchemyTurnRecorder` is the wired implementation (KCH-240);
`NullTurnRecorder` remains for tests and construction without a database.
`record()` MUST NEVER RAISE: a lost audit row must not fail the user's
answer, so an implementation swallows and counts its own failures.
`TurnRecord.user_text` is
what the user TYPED, and the text of the FINAL event in `events` is the
answer REHYDRATED (real names, rupee amounts): both are NPI, so any
implementation that persists them must encrypt them at rest (ARB D-15) -- the
application layer does not decide storage. Every other event, and the
`completions`, carry tokens only.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from loan_manager.application.agent.llm_port import Completion
from loan_manager.application.agent.trace import TraceEvent, TurnOutcome


@dataclass(frozen=True)
class ToolTiming:
    """How long one tool call took (the handler run, not the model's wait)."""

    tool: str
    latency_ms: float


@dataclass(frozen=True)
class TurnRecord:
    conversation_id: str
    turn_id: str
    prompt_version: str
    user_text: str
    outcome: TurnOutcome
    step_count: int
    events: tuple[TraceEvent, ...]
    completions: tuple[Completion, ...]
    latency_ms: int | None = None
    # One entry per completion, in order: True when an earlier route failed and
    # another answered (`RoutedCompletion.fell_back`). Empty = not recorded.
    fell_back: tuple[bool, ...] = ()
    # One entry per tool handler that ran (refused calls never reach one).
    tool_timings: tuple[ToolTiming, ...] = ()
    # Wave 3 (Q40): the user id of whoever asked, so only they can rate the turn (AF4). Kept
    # inside the encrypted trace blob, never in a plaintext column. None: not known.
    asked_by: str | None = None

    @property
    def fallback_calls(self) -> int:
        return sum(1 for f in self.fell_back if f)

    @property
    def fallback_rate(self) -> Decimal | None:
        """Share of this turn's model calls that fell back to another route;
        None when the turn made no call or did not record it."""
        if not self.completions or len(self.fell_back) != len(self.completions):
            return None
        return Decimal(self.fallback_calls) / Decimal(len(self.completions))

    @property
    def tool_latency_ms(self) -> float:
        """Total time spent in tool handlers."""
        return sum(t.latency_ms for t in self.tool_timings)


class TurnRecorder(Protocol):
    """`record()` must never raise (see the module docstring)."""

    def record(self, record: TurnRecord) -> None: ...


class NullTurnRecorder:
    def record(self, record: TurnRecord) -> None:
        return None
