"""Agent metrics over finished turns (ARB D-19 item 18; GH #75).

Pure and storage-free: every function takes values and returns values. Lane I
persists and shows the operational ones; the quality ones also go to Arize as
span attributes (`turn_quality_scores`).

Rules this module keeps:
- Money is `Decimal`, never `float`. A completion with no price (`cost_usd is
  None`) is counted as unknown, never as zero.
- A metric that cannot be computed is `None` (or `Availability.UNAVAILABLE`),
  never `0`. The approvals metric stays unavailable until owner-edit tracking
  exists (another lane adds the field).
- Nothing here holds a name or an amount from the ledger: inputs are the
  tokenised `TurnRecord` and numbers.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum

from loan_manager.application.agent.graph.contract import StepVerdict
from loan_manager.application.agent.grounding import production_scores
from loan_manager.application.interfaces.tracing import AttributeValue
from loan_manager.application.interfaces.turn_recorder import TurnRecord

_FOUR_DP = Decimal("0.0001")
_CENT_FRACTION = Decimal("0.000001")  # cost keeps 6 places: calls cost fractions of a cent


class Availability(str, Enum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class ToolTiming:
    tool: str
    latency_ms: float


@dataclass(frozen=True)
class TurnSample:
    """One finished turn plus what the record does not carry.

    `fallbacks`: model calls that fell back to another route (None = unknown).
    `tool_timings`: per tool call; empty until the graph records them.
    `verdicts`: the judge's verdicts for the turn's steps.
    """

    record: TurnRecord
    recorded_at: datetime
    fallbacks: int | None = None
    tool_timings: tuple[ToolTiming, ...] = ()
    verdicts: tuple[StepVerdict, ...] = ()


@dataclass(frozen=True)
class Percentiles:
    p50: float
    p95: float
    p99: float
    count: int


def _ratio(num: int, den: int) -> Decimal | None:
    if den == 0:
        return None
    return (Decimal(num) / Decimal(den)).quantize(_FOUR_DP, rounding=ROUND_HALF_UP)


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile, q in (0, 100]. Empty input gives None."""
    if not values:
        return None
    if not 0 < q <= 100:
        raise ValueError("q must be in (0, 100]")
    ordered = sorted(values)
    rank = math.ceil(q / 100 * len(ordered))
    return ordered[max(rank, 1) - 1]


def percentiles(values: Sequence[float]) -> Percentiles | None:
    if not values:
        return None
    return Percentiles(
        percentile(values, 50), percentile(values, 95), percentile(values, 99), len(values)
    )  # type: ignore[arg-type]


# -- latency -----------------------------------------------------------------


def turn_latency(samples: Sequence[TurnSample]) -> Percentiles | None:
    return percentiles(
        [float(s.record.latency_ms) for s in samples if s.record.latency_ms is not None]
    )


def model_call_latency(samples: Sequence[TurnSample]) -> Percentiles | None:
    return percentiles([float(c.usage.latency_ms) for s in samples for c in s.record.completions])


def tool_call_latency(samples: Sequence[TurnSample]) -> Percentiles | None:
    """None until tool timings are supplied (the turn record does not hold them)."""
    return percentiles([t.latency_ms for s in samples for t in s.tool_timings])


# -- volume ------------------------------------------------------------------


@dataclass(frozen=True)
class StepStats:
    mean: Decimal
    p95: float
    turns: int


def steps_per_turn(samples: Sequence[TurnSample]) -> StepStats | None:
    steps = [s.record.step_count for s in samples]
    if not steps:
        return None
    mean = (Decimal(sum(steps)) / Decimal(len(steps))).quantize(_FOUR_DP, rounding=ROUND_HALF_UP)
    return StepStats(mean, percentile([float(n) for n in steps], 95), len(steps))  # type: ignore[arg-type]


@dataclass(frozen=True)
class TokenTotals:
    prompt: int
    completion: int
    calls_without_usage: int  # the provider sent no usage block: unknown, not 0


def token_totals(samples: Sequence[TurnSample]) -> TokenTotals:
    prompt = completion = missing = 0
    for sample in samples:
        for c in sample.record.completions:
            if c.usage.prompt_tokens is None or c.usage.completion_tokens is None:
                missing += 1
            prompt += c.usage.prompt_tokens or 0
            completion += c.usage.completion_tokens or 0
    return TokenTotals(prompt, completion, missing)


def fallback_rate(samples: Sequence[TurnSample]) -> Decimal | None:
    """Share of model calls that fell back. None when no sample says."""
    known = [s for s in samples if s.fallbacks is not None]
    calls = sum(len(s.record.completions) for s in known)
    return _ratio(sum(s.fallbacks or 0 for s in known), calls)


def outcome_mix(samples: Sequence[TurnSample]) -> dict[str, Decimal]:
    counts = Counter(s.record.outcome.value for s in samples)
    return {k: _ratio(v, len(samples)) for k, v in sorted(counts.items())}  # type: ignore[misc]


# -- cost (Decimal USD) --------------------------------------------------------


@dataclass(frozen=True)
class CostSummary:
    per_turn_mean: Decimal | None
    total: Decimal
    month_to_date: Decimal
    calls_unpriced: int  # completions with cost_usd None: counted, never as zero
    turns: int


def turn_cost(record: TurnRecord) -> tuple[Decimal, int]:
    """(known cost in USD, completions with no price)."""
    total, unpriced = Decimal(0), 0
    for c in record.completions:
        if c.usage.cost_usd is None:
            unpriced += 1
        else:
            total += c.usage.cost_usd
    return total, unpriced


def cost_summary(samples: Sequence[TurnSample], now: datetime) -> CostSummary:
    total = month = Decimal(0)
    unpriced = 0
    for sample in samples:
        cost, missing = turn_cost(sample.record)
        total += cost
        unpriced += missing
        at = sample.recorded_at
        if (at.year, at.month) == (now.year, now.month):
            month += cost
    mean = None
    if samples:
        mean = (total / Decimal(len(samples))).quantize(_CENT_FRACTION, rounding=ROUND_HALF_UP)
    return CostSummary(mean, total, month, unpriced, len(samples))


# -- quality -------------------------------------------------------------------


@dataclass(frozen=True)
class Groundedness:
    turns_scored: int
    fully_grounded: int
    rate: Decimal | None  # share of scored turns whose every fact came from a tool
    mean_faithfulness: Decimal | None
    raw_money_leaks: int


def groundedness(samples: Sequence[TurnSample]) -> Groundedness:
    scored = full = leaks = 0
    total = Decimal(0)
    for sample in samples:
        scores = production_scores(sample.record.events, sample.record.completions)
        if scores is None:
            continue
        value = Decimal(scores["faithfulness_proxy"])
        scored += 1
        total += value
        full += 1 if value == 1 else 0
        leaks += 1 if scores["raw_money_leak"] else 0
    mean = (total / scored).quantize(_FOUR_DP, rounding=ROUND_HALF_UP) if scored else None
    return Groundedness(scored, full, _ratio(full, scored), mean, leaks)


@dataclass(frozen=True)
class JudgeSummary:
    verdicts: int
    abstain_rate: Decimal | None
    mean_valid_probability: float | None  # over verdicts that did not abstain


def judge_summary(samples: Sequence[TurnSample]) -> JudgeSummary:
    verdicts = [v for s in samples for v in s.verdicts]
    answered = [v.valid_probability for v in verdicts if not v.abstained]
    mean = sum(answered) / len(answered) if answered else None
    return JudgeSummary(len(verdicts), _ratio(len(verdicts) - len(answered), len(verdicts)), mean)


@dataclass(frozen=True)
class EvalAccuracy:
    passed: int
    total: int
    accuracy: Decimal | None


def eval_accuracy(results: Mapping[str, bool]) -> EvalAccuracy:
    """`results` maps a case id to pass or fail, from the eval set's scorer."""
    passed = sum(1 for ok in results.values() if ok)
    return EvalAccuracy(passed, len(results), _ratio(passed, len(results)))


# -- approvals -----------------------------------------------------------------


class ProposalStatus(str, Enum):
    APPROVED = "approved"
    REJECTED = "rejected"
    PENDING = "pending"


@dataclass(frozen=True)
class ProposalDecision:
    """`owner_edited` is None while owner-edit tracking does not exist (or for
    a row from before it did): unknown, never False."""

    status: ProposalStatus
    owner_edited: bool | None = None


@dataclass(frozen=True)
class ApprovalMetrics:
    decided: int
    approved: int
    rejected: int
    approved_unedited: int | None
    approved_after_edit: int | None
    approved_unedited_share: Decimal | None
    edit_tracking: Availability


def approval_metrics(decisions: Sequence[ProposalDecision]) -> ApprovalMetrics:
    """Share of agent proposals approved with no owner edit, beside
    approved-after-edit and rejected. If any approved proposal has an unknown
    edit flag, the edit-based numbers are unavailable (None), not zero."""
    approved = [d for d in decisions if d.status is ProposalStatus.APPROVED]
    rejected = sum(1 for d in decisions if d.status is ProposalStatus.REJECTED)
    decided = len(approved) + rejected
    # Unavailable unless there is at least one approved proposal and every
    # approved one carries a known edit flag. All-rejected is still unavailable.
    tracked = bool(approved) and all(d.owner_edited is not None for d in approved)
    if not tracked:
        return ApprovalMetrics(
            decided, len(approved), rejected, None, None, None, Availability.UNAVAILABLE
        )
    unedited = sum(1 for d in approved if d.owner_edited is False)
    return ApprovalMetrics(
        decided,
        len(approved),
        rejected,
        unedited,
        len(approved) - unedited,
        _ratio(unedited, decided),
        Availability.AVAILABLE,
    )


# -- one report ------------------------------------------------------------------


@dataclass(frozen=True)
class AgentMetrics:
    turns: int
    turn_latency: Percentiles | None
    model_call_latency: Percentiles | None
    tool_call_latency: Percentiles | None
    steps: StepStats | None
    tokens: TokenTotals
    fallback_rate: Decimal | None
    outcomes: dict[str, Decimal]
    cost: CostSummary
    groundedness: Groundedness
    judge: JudgeSummary
    approvals: ApprovalMetrics | None = None
    eval_accuracy: EvalAccuracy | None = None


def compute_agent_metrics(
    samples: Sequence[TurnSample],
    now: datetime,
    *,
    decisions: Sequence[ProposalDecision] | None = None,
    eval_results: Mapping[str, bool] | None = None,
) -> AgentMetrics:
    return AgentMetrics(
        turns=len(samples),
        turn_latency=turn_latency(samples),
        model_call_latency=model_call_latency(samples),
        tool_call_latency=tool_call_latency(samples),
        steps=steps_per_turn(samples),
        tokens=token_totals(samples),
        fallback_rate=fallback_rate(samples),
        outcomes=outcome_mix(samples),
        cost=cost_summary(samples, now),
        groundedness=groundedness(samples),
        judge=judge_summary(samples),
        approvals=None if decisions is None else approval_metrics(decisions),
        eval_accuracy=None if eval_results is None else eval_accuracy(eval_results),
    )


def turn_quality_scores(
    record: TurnRecord, verdicts: Sequence[StepVerdict] = ()
) -> dict[str, AttributeValue]:
    """Quality numbers for one turn, as span attributes for
    `TurnTracer.record_quality`. Counts and ratios only: no text."""
    out: dict[str, AttributeValue] = {}
    scores = production_scores(record.events, record.completions)
    if scores is not None:
        out["faithfulness_proxy"] = float(Decimal(scores["faithfulness_proxy"]))
        out["facts_total"] = scores["facts_total"]
        out["facts_unsupported"] = scores["facts_unsupported"]
        out["raw_money_leak"] = bool(scores["raw_money_leak"])
    answered = [v.valid_probability for v in verdicts if not v.abstained]
    out["judge_verdicts"] = len(verdicts)
    out["judge_abstained"] = len(verdicts) - len(answered)
    if answered:
        out["judge_min_valid_probability"] = min(answered)
    return out
