"""Health numbers for the desktop Health view (ARB D-19 items 18-19, lane I).

Three small pieces, all free of storage and Qt:
- `TurnMetricsRecorder`: wraps the turn recorder and also writes turn metrics.
- `instrument_use_cases` / `uninstall_use_case_timing`: time every use-case call
  from the outside, so no use-case code changes.
- `compute_health`: events in, `HealthSnapshot` out. Percentile maths is lane G's
  (`application/agent/metrics.py`); nothing here holds a name or an amount.
"""

from __future__ import annotations

import functools
import logging
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from loan_manager.application.agent.metrics import (
    ApprovalMetrics,
    Percentiles,
    ProposalDecision,
    approval_metrics,
    percentiles,
)
from loan_manager.application.interfaces.identity import IdentityError
from loan_manager.application.interfaces.metrics import (
    KIND_AGENT_TURN,
    KIND_MODEL_CALL,
    KIND_USE_CASE,
    OUTCOME_ERROR,
    OUTCOME_OK,
    OUTCOME_REFUSED,
    FeedbackCounts,
    MetricEvent,
    MetricsSink,
)
from loan_manager.application.interfaces.turn_recorder import TurnRecord, TurnRecorder

logger = logging.getLogger(__name__)

COST_WARN_FRACTION = Decimal("0.8")
_FOUR_DP = Decimal("0.0001")

# Expected domain answers. Anything else that escapes a use case is an error.
REFUSAL_TYPES: tuple[type[BaseException], ...] = (ValueError, IdentityError)


# -- timing use cases from the outside ---------------------------------------


def classify(exc: BaseException) -> str:
    return OUTCOME_REFUSED if isinstance(exc, REFUSAL_TYPES) else OUTCOME_ERROR


_sink: MetricsSink | None = None
_ORIGINALS: dict[tuple[type, str], Callable[..., Any]] = {}


def _wrap(cls: type, method: str, original: Callable[..., Any]) -> Callable[..., Any]:
    name = cls.__name__ if method == "execute" else f"{cls.__name__}.{method}"

    @functools.wraps(original)
    def timed(self: Any, *args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        outcome, error_type = OUTCOME_OK, None
        try:
            result = original(self, *args, **kwargs)
        except Exception as exc:
            outcome, error_type = classify(exc), type(exc).__name__
            _emit(name, started, outcome, error_type)
            raise
        if getattr(result, "success", True) is False:
            outcome = OUTCOME_REFUSED  # a refusal returned as a result, e.g. ApprovalResultDTO
        _emit(name, started, outcome, error_type)
        return result

    timed.__finhive_timed__ = True  # type: ignore[attr-defined]
    return timed


def _emit(name: str, started: float, outcome: str, error_type: str | None) -> None:
    try:
        if _sink is not None:
            _sink.record_use_case(
                name, round((time.perf_counter() - started) * 1000), outcome, error_type
            )
    except Exception as exc:  # noqa: BLE001 - metrics must never reach the caller
        logger.warning("use-case timing not recorded: %s", type(exc).__name__)


def instrument_use_cases(sink: MetricsSink, targets: Sequence[tuple[type, str]]) -> None:
    """Time each (class, method). Idempotent; a second call only swaps the sink."""
    global _sink
    _sink = sink
    for cls, method in targets:
        if (cls, method) in _ORIGINALS:
            continue
        original = getattr(cls, method)
        _ORIGINALS[(cls, method)] = original
        setattr(cls, method, _wrap(cls, method, original))


def uninstall_use_case_timing() -> None:
    global _sink
    for (cls, method), original in _ORIGINALS.items():
        setattr(cls, method, original)
    _ORIGINALS.clear()
    _sink = None


# -- agent turns -------------------------------------------------------------


class TurnMetricsRecorder:
    """Records the turn as before, then hands it to the metrics sink."""

    def __init__(self, inner: TurnRecorder, sink: MetricsSink) -> None:
        self._inner = inner
        self._sink = sink

    def record(self, record: TurnRecord) -> None:
        self._inner.record(record)
        try:
            self._sink.record_agent_turn(record)
        except Exception as exc:  # noqa: BLE001 - the recorder contract: never raise
            logger.warning("agent turn metrics not recorded: %s", type(exc).__name__)

    def __getattr__(self, name: str) -> Any:  # failure_count etc. of the inner one
        return getattr(self._inner, name)


# -- the snapshot --------------------------------------------------------------


@dataclass(frozen=True)
class UseCaseStats:
    name: str
    calls: int
    latency: Percentiles
    peak_per_minute: int
    errors: int
    refusals: int
    failure_rate: Decimal  # unhandled errors over all calls


@dataclass(frozen=True)
class AgentStats:
    turns: int
    turn_latency: Percentiles | None
    model_call_latency: Percentiles | None
    outcomes: dict[str, Decimal]
    mean_steps: Decimal | None
    prompt_tokens: int
    completion_tokens: int


@dataclass(frozen=True)
class CostStatus:
    month_to_date: Decimal
    cap: Decimal
    fraction: Decimal | None  # None when the cap is 0
    warning: bool


@dataclass(frozen=True)
class HealthSnapshot:
    since: datetime
    use_cases: tuple[UseCaseStats, ...]
    agent: AgentStats
    cost: CostStatus
    approvals: ApprovalMetrics
    approved_untracked: int  # approved before edit tracking existed
    feedback: FeedbackCounts
    thumbs_up_rate: Decimal | None


def _ratio(num: int, den: int) -> Decimal | None:
    if den == 0:
        return None
    return (Decimal(num) / Decimal(den)).quantize(_FOUR_DP, rounding=ROUND_HALF_UP)


def _peak_per_minute(events: Sequence[MetricEvent]) -> int:
    per_minute = Counter(e.at.replace(second=0, microsecond=0) for e in events)
    return max(per_minute.values(), default=0)


def cost_status(month_to_date: Decimal, cap: Decimal) -> CostStatus:
    fraction = None if cap <= 0 else (month_to_date / cap).quantize(_FOUR_DP, ROUND_HALF_UP)
    warning = cap > 0 and month_to_date >= cap * COST_WARN_FRACTION
    return CostStatus(month_to_date, cap, fraction, warning)


def compute_health(
    events: Sequence[MetricEvent],
    since: datetime,
    *,
    month_to_date: Decimal,
    cap: Decimal,
    decisions: Sequence[ProposalDecision],
    approved_untracked: int,
    feedback: FeedbackCounts,
) -> HealthSnapshot:
    by_name: dict[str, list[MetricEvent]] = {}
    for e in events:
        if e.kind == KIND_USE_CASE:
            by_name.setdefault(e.name, []).append(e)
    use_cases = []
    for name in sorted(by_name):
        rows = by_name[name]
        errors = sum(1 for e in rows if e.outcome == OUTCOME_ERROR)
        refusals = sum(1 for e in rows if e.outcome == OUTCOME_REFUSED)
        latency = percentiles([float(e.duration_ms) for e in rows])
        assert latency is not None  # rows is never empty
        use_cases.append(
            UseCaseStats(
                name,
                len(rows),
                latency,
                _peak_per_minute(rows),
                errors,
                refusals,
                _ratio(errors, len(rows)) or Decimal(0),
            )
        )

    turns = [e for e in events if e.kind == KIND_AGENT_TURN]
    calls = [e for e in events if e.kind == KIND_MODEL_CALL]
    outcome_counts = Counter(e.outcome for e in turns)
    steps = [e.steps for e in turns if e.steps is not None]
    agent = AgentStats(
        turns=len(turns),
        turn_latency=percentiles([float(e.duration_ms) for e in turns]),
        model_call_latency=percentiles([float(e.duration_ms) for e in calls]),
        outcomes={k: _ratio(v, len(turns)) for k, v in sorted(outcome_counts.items())},  # type: ignore[misc]
        mean_steps=_ratio(sum(steps), len(steps)) if steps else None,
        prompt_tokens=sum(e.prompt_tokens or 0 for e in turns),
        completion_tokens=sum(e.completion_tokens or 0 for e in turns),
    )
    return HealthSnapshot(
        since=since,
        use_cases=tuple(use_cases),
        agent=agent,
        cost=cost_status(month_to_date, cap),
        approvals=approval_metrics(decisions),
        approved_untracked=approved_untracked,
        feedback=feedback,
        thumbs_up_rate=_ratio(feedback.up, feedback.up + feedback.down),
    )


WINDOW = timedelta(days=7)
