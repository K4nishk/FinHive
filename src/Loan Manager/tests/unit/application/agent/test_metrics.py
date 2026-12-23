from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from loan_manager.application.agent import metrics as m
from loan_manager.application.agent.graph.contract import JudgeMode, StepVerdict
from loan_manager.application.agent.llm_port import Completion, Usage
from loan_manager.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from loan_manager.application.interfaces.turn_recorder import TurnRecord

NOW = datetime(2026, 12, 15, 10, 0)


def _comp(cost="0.01", pt=100, ct=10, lat=500.0, content="G001 owes AMOUNT_1", calls=()):
    cost_v = None if cost is None else Decimal(cost)
    return Completion(content, tuple(calls), "stop", "m", Usage(pt, ct, lat, cost_v, "v1"))


def _sample(
    outcome=TurnOutcome.ANSWERED,
    steps=2,
    lat=1000,
    comps=None,
    when=NOW,
    events=(),
    fallbacks=None,
    verdicts=(),
    tools=(),
):
    rec = TurnRecord(
        "c",
        "t",
        "p",
        "q",
        outcome,
        steps,
        tuple(events),
        tuple(comps if comps is not None else [_comp(), _comp()]),
        lat,
    )
    return m.TurnSample(rec, when, fallbacks, tuple(tools), tuple(verdicts))


def test_percentile_is_nearest_rank():
    data = [float(i) for i in range(1, 101)]
    assert (m.percentile(data, 50), m.percentile(data, 95), m.percentile(data, 99)) == (50, 95, 99)
    assert m.percentile([1.0, 2.0, 3.0, 4.0, 5.0], 50) == 3.0
    assert m.percentile([1.0, 2.0, 3.0, 4.0], 95) == 4.0
    assert m.percentile([], 50) is None and m.percentile([7.0], 99) == 7.0
    with pytest.raises(ValueError):
        m.percentile([1.0], 0)


def test_latencies_cover_turn_model_call_and_tool_call():
    samples = [
        _sample(lat=x, comps=[_comp(lat=x / 2)], tools=[m.ToolTiming("query_securities", x / 10)])
        for x in (100, 200, 300, 400)
    ]
    assert m.turn_latency(samples) == m.Percentiles(200, 400, 400, 4)
    assert m.model_call_latency(samples).p50 == 100
    assert m.tool_call_latency(samples).p99 == 40
    assert m.tool_call_latency([_sample()]) is None  # no timings: unavailable, not zero


def test_a_turn_with_no_latency_is_left_out_not_counted_as_zero():
    assert m.turn_latency([_sample(lat=None)]) is None


def test_steps_tokens_fallback_and_outcome_mix():
    samples = [
        _sample(steps=2, fallbacks=1),
        _sample(steps=4, outcome=TurnOutcome.LLM_ERROR, fallbacks=0),
    ]
    assert m.steps_per_turn(samples) == m.StepStats(Decimal("3.0000"), 4.0, 2)
    assert m.token_totals(samples) == m.TokenTotals(400, 40, 0)
    assert m.fallback_rate(samples) == Decimal("0.2500")  # 1 of 4 calls
    assert m.fallback_rate([_sample()]) is None
    assert m.outcome_mix(samples) == {"answered": Decimal("0.5000"), "llm_error": Decimal("0.5000")}


def test_missing_usage_counts_as_unknown_tokens_not_zero_calls():
    c = Completion("x", (), "stop", "m", Usage(None, None, 1.0, None, None))
    assert m.token_totals([_sample(comps=[c])]) == m.TokenTotals(0, 0, 1)


def test_cost_is_decimal_unpriced_is_not_zero_and_month_to_date_filters():
    s = [
        _sample(comps=[_comp("0.0100"), _comp(None)]),
        _sample(comps=[_comp("0.0200")]),
        _sample(comps=[_comp("0.5000")], when=datetime(2026, 11, 30)),
    ]
    c = m.cost_summary(s, NOW)
    assert isinstance(c.total, Decimal) and c.total == Decimal("0.5300")
    assert c.month_to_date == Decimal("0.0300") and c.calls_unpriced == 1
    assert c.per_turn_mean == Decimal("0.176667")
    assert m.cost_summary([], NOW).per_turn_mean is None


def test_no_float_in_money_fields():
    c = m.cost_summary([_sample()], NOW)
    assert all(isinstance(v, Decimal) for v in (c.total, c.month_to_date, c.per_turn_mean))


def _grounded_events(answer_fact_in_context=True):
    payload = {"ref_ids": ["2026_04_001"], "total_amount": "AMOUNT_1", "who": "G001"}
    return [
        TraceEvent(
            TraceKind.OBSERVATION,
            1,
            6,
            "",
            "query_securities",
            payload if answer_fact_in_context else {},
        )
    ]


def test_groundedness_scores_supported_and_unsupported_answers():
    good = _sample(comps=[_comp(content="G001 owes AMOUNT_1")], events=_grounded_events())
    bad = _sample(comps=[_comp(content="G001 owes AMOUNT_9")], events=_grounded_events())
    nofact = _sample(comps=[_comp(content="hello")])
    g = m.groundedness([good, bad, nofact])
    assert (g.turns_scored, g.fully_grounded) == (3, 2)
    assert g.rate == Decimal("0.6667") and g.raw_money_leaks == 0
    assert m.groundedness([]).rate is None


def test_groundedness_flags_a_raw_money_leak():
    s = _sample(comps=[_comp(content="they owe ₹2,50,000")])
    assert m.groundedness([s]).raw_money_leaks == 1


def test_judge_summary_counts_abstentions():
    v = lambda p, a: StepVerdict(p, a, JudgeMode.SHADOW, "laya", 1.0)  # noqa: E731
    s = _sample(verdicts=[v(0.9, False), v(0.5, False), v(0.0, True)])
    j = m.judge_summary([s])
    assert j.verdicts == 3 and j.abstain_rate == Decimal("0.3333")
    assert j.mean_valid_probability == pytest.approx(0.7)
    assert m.judge_summary([]).abstain_rate is None


def test_eval_accuracy():
    assert m.eval_accuracy({"a": True, "b": False, "c": True}).accuracy == Decimal("0.6667")
    assert m.eval_accuracy({}).accuracy is None


A, R, P = m.ProposalStatus.APPROVED, m.ProposalStatus.REJECTED, m.ProposalStatus.PENDING


def test_approvals_when_edit_tracking_exists():
    d = [
        m.ProposalDecision(A, False),
        m.ProposalDecision(A, False),
        m.ProposalDecision(A, True),
        m.ProposalDecision(R),
        m.ProposalDecision(P),
    ]
    a = m.approval_metrics(d)
    assert (a.decided, a.approved, a.rejected) == (4, 3, 1)
    assert (a.approved_unedited, a.approved_after_edit) == (2, 1)
    assert a.approved_unedited_share == Decimal("0.5000")
    assert a.edit_tracking is m.Availability.AVAILABLE


def test_approvals_are_unavailable_not_zero_without_edit_tracking():
    a = m.approval_metrics(
        [m.ProposalDecision(A), m.ProposalDecision(A, False), m.ProposalDecision(R)]
    )
    assert a.edit_tracking is m.Availability.UNAVAILABLE
    assert a.approved_unedited is None and a.approved_after_edit is None
    assert a.approved_unedited_share is None
    assert (a.approved, a.rejected) == (2, 1)  # counts that do not need the field still show


def test_approvals_with_nothing_decided_are_unavailable():
    assert m.approval_metrics([]).approved_unedited_share is None


def test_compute_agent_metrics_assembles_everything():
    out = m.compute_agent_metrics(
        [_sample()], NOW, decisions=[m.ProposalDecision(R)], eval_results={"x": True}
    )
    assert out.turns == 1 and out.approvals.rejected == 1 and out.eval_accuracy.passed == 1
    assert m.compute_agent_metrics([], NOW).approvals is None


def test_turn_quality_scores_are_plain_attribute_values():
    rec = _sample(comps=[_comp(content="G001 owes AMOUNT_1")], events=_grounded_events()).record
    v = StepVerdict(0.9, False, JudgeMode.SHADOW, "laya", 1.0)
    q = m.turn_quality_scores(rec, [v, StepVerdict(0.0, True, JudgeMode.SHADOW, "laya", 1.0)])
    assert q["faithfulness_proxy"] == 1.0 and q["raw_money_leak"] is False
    assert q["judge_verdicts"] == 2 and q["judge_abstained"] == 1
    assert q["judge_min_valid_probability"] == 0.9
    assert all(isinstance(x, (str, int, float, bool)) for x in q.values())


def test_all_rejected_is_still_unavailable_for_the_edit_based_numbers():
    a = m.approval_metrics([m.ProposalDecision(R), m.ProposalDecision(R)])
    assert a.edit_tracking is m.Availability.UNAVAILABLE
    assert a.approved_unedited_share is None and (a.approved, a.rejected) == (0, 2)
