"""Lane I: the use-case timer, the turn-metrics recorder and the health maths."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from loan_manager.application.agent.metrics import Availability, ProposalDecision, ProposalStatus
from loan_manager.application.health_metrics import (
    TurnMetricsRecorder,
    compute_health,
    cost_status,
    instrument_use_cases,
    uninstall_use_case_timing,
)
from loan_manager.application.interfaces.identity import ForbiddenError, Role
from loan_manager.application.interfaces.metrics import (
    KIND_AGENT_TURN,
    KIND_MODEL_CALL,
    KIND_USE_CASE,
    FeedbackCounts,
    MetricEvent,
)

NOW = datetime(2026, 12, 2, 10, 0, 0)


class Sink:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.turns: list = []

    def record_use_case(self, name, duration_ms, outcome, error_type=None) -> None:
        self.calls.append((name, outcome, error_type))

    def record_agent_turn(self, record) -> None:
        self.turns.append(record)


class Result:
    def __init__(self, success: bool) -> None:
        self.success = success


class Demo:
    def execute(self, kind: str):
        if kind == "ok":
            return "fine"
        if kind == "refused-result":
            return Result(False)
        if kind == "value":
            raise ValueError("Anil Kumar owes 150000")
        if kind == "forbidden":
            raise ForbiddenError(Role.OWNER, Role.VIEWER)
        raise RuntimeError("Anil Kumar 150000 broke")

    def other(self) -> str:
        return "other"


@pytest.fixture
def sink():
    s = Sink()
    instrument_use_cases(s, [(Demo, "execute")])
    yield s
    uninstall_use_case_timing()


def test_timer_records_name_and_outcome_for_ok_refusals_and_errors(sink) -> None:
    d = Demo()
    assert d.execute("ok") == "fine"
    assert d.execute("refused-result").success is False
    for kind in ("value", "forbidden", "boom"):
        with pytest.raises((ValueError, ForbiddenError, RuntimeError)):
            d.execute(kind)
    assert sink.calls == [
        ("Demo", "ok", None),
        ("Demo", "refused", None),
        ("Demo", "refused", "ValueError"),
        ("Demo", "refused", "ForbiddenError"),
        ("Demo", "error", "RuntimeError"),
    ]


def test_timer_never_stores_exception_text(sink) -> None:
    with pytest.raises(RuntimeError):
        Demo().execute("boom")
    assert "Anil" not in repr(sink.calls) and "150000" not in repr(sink.calls)


def test_a_failing_sink_never_reaches_the_caller(caplog) -> None:
    class Broken(Sink):
        def record_use_case(self, *a, **k):
            raise OSError("disk says Anil Kumar 150000")

    instrument_use_cases(Broken(), [(Demo, "execute")])
    try:
        with caplog.at_level(logging.WARNING):
            assert Demo().execute("ok") == "fine"
    finally:
        uninstall_use_case_timing()
    assert "OSError" in caplog.text and "Anil" not in caplog.text and "150000" not in caplog.text


def test_uninstall_restores_the_original_method() -> None:
    original = Demo.execute
    instrument_use_cases(Sink(), [(Demo, "execute")])
    assert Demo.execute is not original
    uninstall_use_case_timing()
    assert Demo.execute is original


def test_instrumenting_twice_wraps_once() -> None:
    s = Sink()
    instrument_use_cases(s, [(Demo, "execute")])
    instrument_use_cases(s, [(Demo, "execute")])
    try:
        Demo().execute("ok")
    finally:
        uninstall_use_case_timing()
    assert len(s.calls) == 1


def test_turn_recorder_hands_the_turn_to_both_and_survives_a_failing_sink() -> None:
    inner_seen, sink_seen = [], []

    class Inner:
        failure_count = 3

        def record(self, r):
            inner_seen.append(r)

    class Bad:
        def record_agent_turn(self, r):
            sink_seen.append(r)
            raise RuntimeError("x")

    rec = TurnMetricsRecorder(Inner(), Bad())
    rec.record("turn")
    assert inner_seen == ["turn"] and sink_seen == ["turn"]
    assert rec.failure_count == 3


def _uc(name, ms, outcome="ok", at=NOW) -> MetricEvent:
    return MetricEvent(at, KIND_USE_CASE, name, ms, outcome)


def _snapshot(events, **kw):
    args = dict(
        month_to_date=Decimal("0"),
        cap=Decimal("5"),
        decisions=[],
        approved_untracked=0,
        feedback=FeedbackCounts(0, 0),
    )
    args.update(kw)
    return compute_health(events, NOW - timedelta(days=7), **args)


def test_use_case_percentiles_failure_rate_and_refusals_counted_apart() -> None:
    events = [_uc("A", ms) for ms in range(10, 110, 10)]  # 10..100
    events += [_uc("A", 5, "refused"), _uc("A", 5, "error")]
    s = _snapshot(events)
    (a,) = s.use_cases
    assert (a.calls, a.errors, a.refusals) == (12, 1, 1)
    assert a.failure_rate == Decimal("0.0833")  # 1 error over 12 calls, refusals excluded
    assert a.latency.p50 == 40 and a.latency.p95 == 100
    assert a.peak_per_minute == 12


def test_peak_per_minute_is_the_busiest_minute() -> None:
    events = [_uc("A", 1, at=NOW)] * 3 + [_uc("A", 1, at=NOW + timedelta(minutes=5))]
    assert _snapshot(events).use_cases[0].peak_per_minute == 3


def test_agent_stats_from_turn_and_model_call_events() -> None:
    def turn(ms, o):
        return MetricEvent(
            NOW,
            KIND_AGENT_TURN,
            "agent_turn",
            ms,
            o,
            steps=2,
            prompt_tokens=10,
            completion_tokens=5,
        )

    call = MetricEvent(NOW, KIND_MODEL_CALL, "m/one", 40, "ok")
    s = _snapshot([turn(100, "answered"), turn(300, "answered"), turn(200, "step_cap"), call])
    a = s.agent
    assert a.turns == 3 and a.turn_latency.p50 == 200 and a.turn_latency.p99 == 300
    assert a.outcomes == {"answered": Decimal("0.6667"), "step_cap": Decimal("0.3333")}
    assert a.model_call_latency.p50 == 40
    assert (a.prompt_tokens, a.completion_tokens, a.mean_steps) == (30, 15, Decimal("2.0000"))


def test_no_data_gives_empty_not_zero() -> None:
    s = _snapshot([])
    assert s.use_cases == ()
    assert s.agent.turns == 0 and s.agent.turn_latency is None and s.agent.mean_steps is None
    assert s.approvals.edit_tracking is Availability.UNAVAILABLE
    assert s.thumbs_up_rate is None


def test_cost_warning_starts_at_eighty_percent_of_the_cap() -> None:
    assert not cost_status(Decimal("3.99"), Decimal("5")).warning
    assert cost_status(Decimal("4.00"), Decimal("5")).warning
    assert cost_status(Decimal("0"), Decimal("0")).fraction is None
    assert not cost_status(Decimal("1"), Decimal("0")).warning


def test_thumbs_up_rate_and_approvals_flow_through() -> None:
    s = _snapshot(
        [],
        feedback=FeedbackCounts(3, 1),
        decisions=[
            ProposalDecision(ProposalStatus.APPROVED, False),
            ProposalDecision(ProposalStatus.REJECTED),
        ],
    )
    assert s.thumbs_up_rate == Decimal("0.7500")
    assert s.approvals.approved_unedited == 1 and s.approvals.rejected == 1
