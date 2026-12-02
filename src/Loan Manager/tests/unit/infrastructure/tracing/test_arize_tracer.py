# ruff: noqa: E402
"""ArizeTurnTracer over an in-memory exporter. No network: the real OTLP
exporter is never built here."""

from __future__ import annotations

import pytest

from tests.unit.infrastructure.tracing.otel import require_module

require_module("opentelemetry.sdk")
from loan_manager.application.agent.trace import TraceEvent, TraceKind
from loan_manager.infrastructure.tracing import ArizeTurnTracer, RecordingTurnTracer
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.unit.infrastructure.tracing.demo_turn import (
    export_turn,
    ledger_amounts,
    ledger_gate,
    ledger_names,
    run_demo_turn,
)
from tests.unit.infrastructure.tracing.span_scan import find_leaks


def _strings(spans):
    out = []
    for s in spans:
        out += [(s.name, k, v) for k, v in s.attributes.items() if isinstance(v, str)]
        for ev in s.events:
            out += [
                (s.name, f"event.{k}", v) for k, v in ev.attributes.items() if isinstance(v, str)
            ]
    return out


def test_exported_spans_pass_the_span_scan_and_match_the_recording_tracer():
    demo = run_demo_turn()
    exporter = InMemorySpanExporter()
    arize = ArizeTurnTracer(ledger_gate(), exporter=exporter)
    export_turn(arize, demo)
    arize.flush()
    spans = exporter.get_finished_spans()

    rec = RecordingTurnTracer(ledger_gate())
    export_turn(rec, demo)
    assert sorted(s.name for s in spans) == sorted(s.name for s in rec.spans)
    assert find_leaks(_strings(spans), ledger_names(), ledger_amounts()) == []
    assert demo.final_text not in [v for _, _, v in _strings(spans)]
    assert arize.counters["spans_dropped_masking"] == 0


def test_children_are_parented_to_the_turn_span():
    demo = run_demo_turn()
    exporter = InMemorySpanExporter()
    arize = ArizeTurnTracer(ledger_gate(), exporter=exporter)
    export_turn(arize, demo)
    spans = exporter.get_finished_spans()
    root = next(s for s in spans if s.name == "turn")
    kids = [s for s in spans if s.name != "turn"]
    assert kids and all(k.parent.span_id == root.context.span_id for k in kids)
    assert all(k.context.trace_id == root.context.trace_id for k in kids)


def test_a_planted_name_drops_the_span_before_export_and_counts_it():
    exporter = InMemorySpanExporter()
    arize = ArizeTurnTracer(ledger_gate(), exporter=exporter)
    arize.turn_started("t", "c", {})
    arize.event(
        "t", TraceEvent(TraceKind.OBSERVATION, 1, 6, "", "query_loans", {"who": "Rakesh Sharma"})
    )
    arize.event("t", TraceEvent(TraceKind.OBSERVATION, 1, 6, "", "query_loans", {"count": 1}))
    arize.flush()
    names = [s.name for s in exporter.get_finished_spans()]
    assert names == ["tool_step"] and arize.counters["spans_dropped_masking"] == 1
    assert "Rakesh" not in str([s.attributes for s in exporter.get_finished_spans()])


def test_a_planted_amount_in_the_final_answer_attribute_drops_the_turn_span():
    exporter = InMemorySpanExporter()
    arize = ArizeTurnTracer(ledger_gate(), exporter=exporter)
    arize.turn_started("t", "c", {})
    from loan_manager.application.agent.trace import TurnOutcome

    arize.turn_finished("t", TurnOutcome.ANSWERED, 1, "they owe 2,50,000")
    assert exporter.get_finished_spans() == ()
    assert arize.counters["spans_dropped_masking"] == 1


def test_a_gate_that_crashes_drops_the_span():
    class Boom:
        def check(self, messages):
            raise RuntimeError("x")

    exporter = InMemorySpanExporter()
    arize = ArizeTurnTracer(Boom(), exporter=exporter)
    arize.turn_started("t", "c", {})
    from loan_manager.application.agent.trace import TurnOutcome

    arize.turn_finished("t", TurnOutcome.ANSWERED, 1, "ok")
    assert exporter.get_finished_spans() == ()
    assert arize.counters["spans_dropped_masking"] == 1
    assert arize.counters["tracer_errors"] == 0


def test_real_exporter_needs_credentials_and_never_prints_them():
    with pytest.raises(ValueError) as info:
        ArizeTurnTracer(ledger_gate(), api_key="sk-secret-xyz", space_id=None)
    assert "sk-secret-xyz" not in str(info.value)


def test_shutdown_is_idempotent_and_flush_after_shutdown_is_quiet():
    arize = ArizeTurnTracer(ledger_gate(), exporter=InMemorySpanExporter())
    arize.shutdown()
    arize.shutdown()
    arize.flush()
    assert arize.counters["tracer_errors"] == 0


def test_attribute_names_match_the_installed_openinference_conventions():
    require_module("openinference.semconv.trace")
    from loan_manager.infrastructure.tracing import _base as b
    from openinference.semconv.trace import SpanAttributes as S

    assert b.SPAN_KIND == S.OPENINFERENCE_SPAN_KIND
    assert (b.INPUT_VALUE, b.OUTPUT_VALUE) == (S.INPUT_VALUE, S.OUTPUT_VALUE)
    assert b.LLM_MODEL_NAME == S.LLM_MODEL_NAME
    assert b.LLM_TOKENS_PROMPT == S.LLM_TOKEN_COUNT_PROMPT
    assert b.LLM_TOKENS_COMPLETION == S.LLM_TOKEN_COUNT_COMPLETION
    assert b.LLM_TOKENS_TOTAL == S.LLM_TOKEN_COUNT_TOTAL
    assert b.TOOL_NAME == S.TOOL_NAME
    assert b.SESSION_ID == S.SESSION_ID
