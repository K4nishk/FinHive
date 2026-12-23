from __future__ import annotations

import json
from decimal import Decimal

from loan_manager.application.agent.graph.contract import JudgeMode, StepVerdict
from loan_manager.application.agent.llm_port import Completion, ToolCall, Usage
from loan_manager.application.agent.llm_router import RoutedCompletion, RouteTier
from loan_manager.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from loan_manager.infrastructure.tracing import NoopTurnTracer, RecordingTurnTracer
from loan_manager.infrastructure.tracing._base import SPAN_NAMES

from tests.unit.infrastructure.tracing.demo_turn import ledger_gate


def _routed(**kw):
    usage = Usage(120, 30, 812.5, Decimal("0.0042"), "v1")
    comp = Completion(
        "G001 has AMOUNT_1",
        (ToolCall("c1", "query_securities", '{"status":"overdue"}'),),
        "stop",
        "openai/gpt-6-luna",
        usage,
    )
    return RoutedCompletion(comp, "openrouter-luna", RouteTier.PRIMARY, True, "LLMTimeoutError")


def test_span_names_are_the_four_fixed_names():
    t = RecordingTurnTracer(ledger_gate())
    t.turn_started("t", "c", {})
    t.model_call("t", 1, _routed())
    t.event("t", TraceEvent(TraceKind.ACTION, 1, 6, "{}", "query_securities"))
    t.verdict("t", 1, StepVerdict(0.9, False, JudgeMode.SHADOW, "laya/x", 3.0))
    t.turn_finished("t", TurnOutcome.ANSWERED, 1, "done")
    assert {s.name for s in t.spans} == set(SPAN_NAMES)


def test_model_call_span_carries_route_tier_model_tokens_latency_and_cost_text():
    t = RecordingTurnTracer(ledger_gate())
    t.turn_started("t", "c", {})
    t.model_call("t", 2, _routed())
    a = t.named("model_call")[0].attributes
    assert (a["finhive.route"], a["finhive.tier"], a["llm.model_name"]) == (
        "openrouter-luna",
        "primary",
        "openai/gpt-6-luna",
    )
    assert (
        a["llm.token_count.prompt"],
        a["llm.token_count.completion"],
        a["llm.token_count.total"],
    ) == (120, 30, 150)
    assert a["finhive.latency_ms"] == 812.5
    assert a["finhive.cost_usd"] == "0.0042"  # Decimal as text, never a float
    assert a["finhive.fell_back"] is True and a["finhive.fallback_reason"] == "LLMTimeoutError"
    assert (
        a["llm.output_messages.0.message.tool_calls.0.tool_call.function.name"]
        == "query_securities"
    )


def test_final_event_is_never_exported():
    t = RecordingTurnTracer(ledger_gate())
    t.turn_started("t", "c", {})
    t.event(
        "t",
        TraceEvent(TraceKind.FINAL, 2, 6, "the real answer text", None, None, TurnOutcome.ANSWERED),
    )
    assert t.counters["final_events_ignored"] == 1
    assert [s for s in t.spans if "the real answer text" in str(s.attributes)] == []
    assert t.named("tool_step") == []


def test_turn_span_exports_answer_tokenised_and_outcome():
    t = RecordingTurnTracer(ledger_gate())
    t.turn_started("t", "c", {"input.value": "how much does G001 owe?"})
    t.turn_finished("t", TurnOutcome.INCOMPLETE_ANSWER, 3, "G001 owes AMOUNT_1")
    a = t.turn_spans[0].attributes
    assert a["output.value"] == "G001 owes AMOUNT_1"
    assert a["finhive.outcome"] == "incomplete_answer" and a["finhive.step_count"] == 3


def test_quality_scores_land_on_the_turn_span_with_a_prefix():
    t = RecordingTurnTracer(ledger_gate())
    t.turn_started("t", "c", {})
    t.record_quality("t", {"faithfulness_proxy": 1.0, "facts_unsupported": 0})
    t.turn_finished("t", TurnOutcome.ANSWERED, 1, "ok")
    a = t.turn_spans[0].attributes
    assert a["finhive.quality.faithfulness_proxy"] == 1.0


def test_a_thought_is_a_span_event_and_is_masked_too():
    t = RecordingTurnTracer(ledger_gate())
    t.turn_started("t", "c", {})
    t.event("t", TraceEvent(TraceKind.THOUGHT, 1, 6, "look up G001"))
    t.turn_finished("t", TurnOutcome.ANSWERED, 1, "ok")
    assert t.turn_spans[0].events[0][0] == "thought"

    t2 = RecordingTurnTracer(ledger_gate())
    t2.turn_started("t", "c", {})
    t2.event("t", TraceEvent(TraceKind.THOUGHT, 1, 6, "look up rakesh sharma"))
    t2.turn_finished("t", TurnOutcome.ANSWERED, 1, "ok")
    assert t2.counters["spans_dropped_masking"] == 1  # the thought is dropped
    assert t2.turn_spans[0].events == []  # the turn span survives without it


def test_a_tracer_failure_never_reaches_the_turn():
    class Boom:
        def check(self, messages):
            raise RuntimeError("secret name here")

    t = RecordingTurnTracer(Boom())
    t.turn_started("t", "c", {})
    t.model_call("t", 1, _routed())
    t.turn_finished("t", TurnOutcome.ANSWERED, 1, "ok")
    assert t.spans == [] and t.counters["spans_dropped_masking"] == 2  # unprovable means dropped

    class Bad(RecordingTurnTracer):
        def _open(self, *a, **k):
            raise RuntimeError("secret name here")

    b = Bad(ledger_gate())
    b.turn_started("t", "c", {})  # must not raise
    assert b.counters["tracer_errors"] == 1
    assert "secret" not in json.dumps(b.counters)


def test_noop_tracer_accepts_every_call_and_exports_nothing():
    n = NoopTurnTracer()
    n.turn_started("t", "c", {})
    n.model_call("t", 1, _routed())
    n.event("t", TraceEvent(TraceKind.ACTION, 1, 6))
    n.verdict("t", 1, StepVerdict(0.5, True, JudgeMode.SHADOW, "x", 1.0))
    n.record_quality("t", {})
    n.turn_finished("t", TurnOutcome.ANSWERED, 1, "ok")
    n.flush()
    n.shutdown()
