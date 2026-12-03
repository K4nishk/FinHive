"""Operational metrics ports (ARB D-19 items 19-20, lane I).

NPI rule for everything behind these ports: names of use cases and models,
durations, outcome and exception TYPE names, and counts. Never a borrower name,
group, amount or free text. Implementations must never raise into the caller.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from loan_manager.application.agent.metrics import ProposalDecision
from loan_manager.application.interfaces.turn_recorder import TurnRecord

KIND_USE_CASE = "use_case"
KIND_AGENT_TURN = "agent_turn"
KIND_MODEL_CALL = "model_call"
KIND_CAP_HIT = "cap_hit"  # a spending cap refused a call (Q21): a count, nothing else
KIND_TOOL_CALL = "tool_call"  # one tool handler run inside a turn (#85, lane I debt)

# Use-case outcomes. A refusal is an expected domain answer (validation failed,
# not found, not allowed, `success=False`); an error is anything unhandled.
OUTCOME_OK = "ok"
OUTCOME_REFUSED = "refused"
OUTCOME_ERROR = "error"
# A model call that an earlier route failed to answer (#85): the fallback rate is
# the share of `model_call` events with this outcome.
OUTCOME_FALLBACK = "fallback"


@dataclass(frozen=True)
class MetricEvent:
    at: datetime  # UTC, naive
    kind: str
    name: str
    duration_ms: int
    outcome: str
    error_type: str | None = None
    steps: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    model_calls: int | None = None
    cost_usd: Decimal | None = None
    unpriced_calls: int | None = None


class MetricsSink(Protocol):
    """`record_*` must never raise."""

    def record_use_case(
        self, name: str, duration_ms: int, outcome: str, error_type: str | None = None
    ) -> None: ...

    def record_agent_turn(self, record: TurnRecord) -> None: ...


class NullMetricsSink:
    def record_use_case(
        self, name: str, duration_ms: int, outcome: str, error_type: str | None = None
    ) -> None:
        return None

    def record_agent_turn(self, record: TurnRecord) -> None:
        return None


@dataclass(frozen=True)
class FeedbackCounts:
    up: int
    down: int


class MetricsReader(Protocol):
    def events_since(self, since: datetime) -> Sequence[MetricEvent]: ...

    def proposal_decisions(self) -> tuple[list[ProposalDecision], int]:
        """(decisions with a known edit flag or a rejection, approved with an
        unknown flag)."""
        ...

    def feedback_counts(self, since: datetime) -> FeedbackCounts: ...
