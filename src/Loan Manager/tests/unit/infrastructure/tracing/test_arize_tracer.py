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
        "t",
        TraceEvent(TraceKind.OBSERVATION, 1, 6, "", "query_securities", {"who": "Rakesh Sharma"}),
    )
    arize.event("t", TraceEvent(TraceKind.OBSERVATION, 1, 6, "", "query_securities", {"count": 1}))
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


# --- the SDK's random service.instance.id (one per process, not per resource) ---
# The gate reads a hex run such as "5e05" or "3e5" as scientific notation: 5e5 and
# 3e5 are ledger amounts. About 1 UUID in 60 trips it, and the SDK makes one per
# process, so a whole run (or app session) lost every span.

_UUIDS_THE_GATE_READS_AS_AN_AMOUNT = (
    "03f4c8a5-8783-4b8f-98fc-999a4b1b5e05",
    "a7ad80b5-3e5e-4af2-b893-d354a41d0b71",
    "c734cc6f-795b-46be-8737-0843e9168440",
)


def _pin_instance_id(monkeypatch, value: str) -> None:
    """Make the SDK's per-process instance id `value`, so no test rests on chance."""
    import os

    from opentelemetry.sdk import resources

    monkeypatch.setattr(resources, "_service_instance_id", value)
    monkeypatch.setattr(resources, "_service_instance_id_pid", os.getpid())


def _export_one_span(instance_id: str, monkeypatch):
    _pin_instance_id(monkeypatch, instance_id)
    exporter = InMemorySpanExporter()
    arize = ArizeTurnTracer(ledger_gate(), exporter=exporter)
    assert arize._provider.resource.attributes["service.instance.id"] == instance_id
    arize.turn_started("t", "c", {})
    from loan_manager.application.agent.trace import TurnOutcome

    arize.turn_finished("t", TurnOutcome.ANSWERED, 1, "ok")
    return exporter, arize


@pytest.mark.parametrize("instance_id", _UUIDS_THE_GATE_READS_AS_AN_AMOUNT)
def test_a_random_sdk_instance_id_does_not_drop_the_span(instance_id, monkeypatch):
    exporter, arize = _export_one_span(instance_id, monkeypatch)
    assert [s.name for s in exporter.get_finished_spans()] == ["turn"]
    assert arize.counters["spans_dropped_masking"] == 0


@pytest.mark.parametrize(
    "instance_id",
    [
        "instance-5e05",  # not a UUID, and it reads as an amount
        "03f4c8a5-8783-4b8f-98fc-999a4b1b5e05 Rakesh Sharma",  # a name glued on
        "03f4c8a5-8783-4b8f-98fc-999a4b1b5e05-500000",  # a UUID plus an amount
        "03f4c8a5-8783-1b8f-98fc-999a4b1b5e05",  # right shape, not version 4
        "03F4C8A5-8783-4B8F-98FC-999A4B1B5E05",  # not the canonical lower-case form
    ],
)
def test_a_malformed_instance_id_is_still_screened(instance_id, monkeypatch):
    exporter, arize = _export_one_span(instance_id, monkeypatch)
    assert exporter.get_finished_spans() == ()
    assert arize.counters["spans_dropped_masking"] == 1


def test_the_instance_id_exemption_is_by_exact_key_and_full_uuid_only():
    from loan_manager.infrastructure.tracing.arize import _is_sdk_instance_id

    good = _UUIDS_THE_GATE_READS_AS_AN_AMOUNT[0]
    assert _is_sdk_instance_id("service.instance.id", good)
    assert not _is_sdk_instance_id("service.name", good)
    assert not _is_sdk_instance_id("service.instance.id.x", good)
    assert not _is_sdk_instance_id("model_id", good)
    assert not _is_sdk_instance_id("service.instance.id", good + "\n")
    assert not _is_sdk_instance_id("service.instance.id", 5)


def test_a_planted_name_still_drops_the_span_when_the_instance_id_is_exempt(monkeypatch):
    _pin_instance_id(monkeypatch, _UUIDS_THE_GATE_READS_AS_AN_AMOUNT[0])
    exporter = InMemorySpanExporter()
    arize = ArizeTurnTracer(ledger_gate(), exporter=exporter, project="Rakesh Sharma")
    arize.turn_started("t", "c", {})
    arize.event("t", TraceEvent(TraceKind.OBSERVATION, 1, 6, "", "query_securities", {"count": 1}))
    assert exporter.get_finished_spans() == ()
    assert arize.counters["spans_dropped_masking"] == 1


def test_a_planted_amount_in_a_span_attribute_still_drops_it_with_an_exempt_instance_id(
    monkeypatch,
):
    _pin_instance_id(monkeypatch, _UUIDS_THE_GATE_READS_AS_AN_AMOUNT[1])
    exporter = InMemorySpanExporter()
    arize = ArizeTurnTracer(ledger_gate(), exporter=exporter)
    arize.turn_started("t", "c", {})
    from loan_manager.application.agent.trace import TurnOutcome

    arize.turn_finished("t", TurnOutcome.ANSWERED, 1, "they owe 2,50,000")
    assert exporter.get_finished_spans() == ()
    assert arize.counters["spans_dropped_masking"] == 1
