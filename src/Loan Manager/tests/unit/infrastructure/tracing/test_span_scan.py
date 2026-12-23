"""Span scan (ARB D-19 item 12; OWASP LLM02 on spans): a demo turn is exported
and every attribute is scanned for the demo ledger's names and amounts."""

from __future__ import annotations

from loan_manager.application.agent.trace import TraceEvent, TraceKind
from loan_manager.infrastructure.tracing import RecordingTurnTracer

from tests.unit.infrastructure.tracing.demo_turn import (
    all_strings,
    export_turn,
    ledger_amounts,
    ledger_gate,
    ledger_names,
    run_demo_turn,
)
from tests.unit.infrastructure.tracing.span_scan import find_leaks


class _AcceptAll:
    def check(self, messages):  # a gate that lets anything through
        return None


def test_demo_turn_final_text_is_real_so_the_scan_has_something_to_catch():
    demo = run_demo_turn()
    assert "sharma group" in demo.final_text.lower()
    assert find_leaks([("final", "text", demo.final_text)], ledger_names(), ledger_amounts())


def test_span_scan_passes_on_masked_demo_turn():
    demo = run_demo_turn()
    tracer = RecordingTurnTracer(ledger_gate())
    export_turn(tracer, demo)
    strings = all_strings(tracer.spans)
    assert len(tracer.spans) >= 5  # turn, model calls, tool steps, a verdict
    assert find_leaks(strings, ledger_names(), ledger_amounts()) == []
    assert tracer.counters["spans_dropped_masking"] == 0
    # the tokenised answer was exported, and the rehydrated one was not
    assert any(v == demo.answer_tokenised for _, _, v in strings)
    assert demo.final_text not in [v for _, _, v in strings]


def test_span_scan_fails_on_a_planted_name():
    tracer = RecordingTurnTracer(_AcceptAll())  # no gate in the way
    tracer.turn_started("t", "c", {"input.value": "how much does sharma group owe?"})
    tracer.turn_finished("t", run_demo_turn().run.result.outcome, 1, "G001 owes AMOUNT_1")
    leaks = find_leaks(all_strings(tracer.spans), ledger_names(), ledger_amounts())
    assert any("sharma group" in hit for hit in leaks)


def test_span_scan_fails_on_a_planted_amount_in_indian_grouping():
    tracer = RecordingTurnTracer(_AcceptAll())
    tracer.turn_started("t", "c", {})
    tracer.turn_finished("t", run_demo_turn().run.result.outcome, 1, "they owe 2,50,000 rupees")
    assert any(
        "amount" in hit for hit in find_leaks(all_strings(tracer.spans), (), ledger_amounts())
    )


def test_gate_drops_a_span_with_a_planted_name_and_counts_it():
    tracer = RecordingTurnTracer(ledger_gate())
    tracer.turn_started("t", "c", {})
    tracer.event(
        "t",
        TraceEvent(
            TraceKind.OBSERVATION, 1, 6, "", "query_securities", {"note": "rakesh sharma is late"}
        ),
    )
    tracer.event("t", TraceEvent(TraceKind.OBSERVATION, 1, 6, "", "query_securities", {"count": 2}))
    assert tracer.counters["spans_dropped_masking"] == 1
    assert [s.name for s in tracer.spans] == ["tool_step"]  # the clean one survived
    assert find_leaks(all_strings(tracer.spans), ledger_names(), ledger_amounts()) == []
