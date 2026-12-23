"""Fix cycle for the Opus review of d95be04: B1, B2, S1, S2, S6 and the factory nit."""

from __future__ import annotations

import logging
import socket
import threading
import time
from types import SimpleNamespace

import pytest
from loan_manager.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from loan_manager.infrastructure.tracing import (
    NoopTurnTracer,
    PatternMaskingGate,
    RecordingTurnTracer,
    build_tracer,
)
from loan_manager.infrastructure.tracing import factory as factory_mod
from loan_manager.infrastructure.tracing.masking import normalise_for_check, screen_attributes

from tests.unit.infrastructure.tracing.otel import require_module

NAMES = ["Ramesh Kumar", "José Núñez"]
AMOUNTS = [100000, 250000]


def _gate():
    return PatternMaskingGate(NAMES, AMOUNTS)


def _arize():
    require_module("opentelemetry.sdk")
    from loan_manager.infrastructure.tracing import ArizeTurnTracer
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    return ArizeTurnTracer(_gate(), exporter=exporter), exporter


# -- B1: what the gate sees ------------------------------------------------------------


@pytest.mark.parametrize(
    "attrs",
    [
        {"amount": 250000},
        {"amount": 100000.0},
        {"people": ("Ramesh Kumar",)},
        {"people": ["fine", "Ramesh Kumar"]},
        {"Ramesh Kumar owes 250000": "x"},
        {"counts": (1, 2, 3)},
    ],
    ids=["int", "float", "tuple-name", "list-name", "key", "tuple-numbers"],
)
def test_turn_attributes_with_hidden_leaks_are_dropped(attrs):
    arize, exporter = _arize()
    arize.turn_started("t", "c", attrs)
    arize.turn_finished("t", TurnOutcome.ANSWERED, 1, "ok")
    assert exporter.get_finished_spans() == ()
    assert arize.counters["spans_dropped_masking"] >= 1


def test_allowed_numbers_still_export():
    arize, exporter = _arize()
    arize.turn_started("t", "c", {})
    arize.record_quality("t", {"facts_total": 3})
    arize.turn_finished("t", TurnOutcome.ANSWERED, 2, "ok")
    (span,) = exporter.get_finished_spans()
    assert span.attributes["finhive.step_count"] == 2
    assert span.attributes["finhive.quality.facts_total"] == 3


def _fake_span(**kw):
    base = {
        "name": "tool_step",
        "attributes": {},
        "events": (),
        "status": SimpleNamespace(description=None),
        "resource": SimpleNamespace(attributes={"service.name": "finhive"}),
    }
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    "span",
    [
        _fake_span(name="Ramesh Kumar lookup"),
        _fake_span(status=SimpleNamespace(description="failed for Ramesh Kumar")),
        _fake_span(events=(SimpleNamespace(name="Ramesh Kumar", attributes={}),)),
        _fake_span(events=(SimpleNamespace(name="e", attributes={"x": ("Ramesh Kumar",)}),)),
        _fake_span(attributes={"k": 250000}),
        _fake_span(resource=SimpleNamespace(attributes={"service.name": "Ramesh Kumar"})),
    ],
    ids=["name", "status", "event-name", "event-attr", "number", "resource"],
)
def test_the_export_processor_checks_names_status_events_and_numbers(span):
    require_module("opentelemetry.sdk")
    from loan_manager.infrastructure.tracing.arize import _MaskingSpanProcessor

    forwarded, dropped = [], []
    inner = SimpleNamespace(on_end=forwarded.append)
    _MaskingSpanProcessor(inner, _gate(), lambda: dropped.append(1)).on_end(span)
    assert forwarded == [] and dropped == [1]


def test_the_export_processor_forwards_a_clean_span():
    require_module("opentelemetry.sdk")
    from loan_manager.infrastructure.tracing.arize import _MaskingSpanProcessor

    forwarded = []
    inner = SimpleNamespace(on_end=forwarded.append)
    span = _fake_span(attributes={"finhive.step": 2, "finhive.route": "r"})
    _MaskingSpanProcessor(inner, _gate(), lambda: None).on_end(span)
    assert forwarded == [span]


# -- B2: the gate sees the whole value, then it is clipped ---------------------------------


def test_a_name_beyond_the_clip_limit_drops_the_span():
    from loan_manager.infrastructure.tracing._base import MAX_ATTR_CHARS

    text = "x" * (MAX_ATTR_CHARS + 50) + " Ramesh Kumar"
    for make in (lambda: RecordingTurnTracer(_gate()), lambda: _arize()[0]):
        tracer = make()
        tracer.turn_started("t", "c", {})
        tracer.event("t", TraceEvent(TraceKind.ACTION, 1, 6, text, "query_securities"))
        assert tracer.counters["spans_dropped_masking"] == 1


def test_a_long_clean_value_is_clipped_after_the_check():
    from loan_manager.infrastructure.tracing._base import MAX_ATTR_CHARS

    tracer = RecordingTurnTracer(_gate())
    tracer.turn_started("t", "c", {})
    tracer.event(
        "t", TraceEvent(TraceKind.ACTION, 1, 6, "x" * (MAX_ATTR_CHARS * 2), "query_securities")
    )
    value = tracer.named("tool_step")[0].attributes["input.value"]
    assert len(value) < MAX_ATTR_CHARS + 30 and value.endswith("[clipped]")


# -- S6: normalisation ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Ra​mesh Kumar",  # zero-width space
        "Ramesh   Kumar",  # extra spaces
        "Rames­h Kumar",  # soft hyphen
        "\\u0052amesh Kumar",  # JSON escape
        "José Nüñez",  # NFD
        "owes 1e5",  # scientific notation of 100000
        "one lakh rupees",
        "2 crore",
        "Ramesh",  # a bare first name
        "Kumar",
        "ＲＡＭＥＳＨ　ＫＵＭＡＲ",  # full-width
    ],
)
def test_the_gate_catches_obfuscated_leaks(text):
    assert screen_attributes(_gate(), {"k": text}) is False


@pytest.mark.parametrize(
    ("gate_name", "text"),
    [
        ("ramesh", "Ra\u200bmesh"),  # zero-width space
        ("ramesh", "Rame\u00adsh"),  # soft hyphen
        ("ramesh", "\\u0052amesh"),  # JSON escape
        ("ab cd ef", "ab   cd\tef"),  # whitespace runs
    ],
)
def test_each_normalisation_step_matters_on_its_own(gate_name, text):
    """Single-word or short-part names, so the bare-name rule cannot help."""
    assert screen_attributes(PatternMaskingGate([gate_name], []), {"k": text}) is False


def test_normaliser_output():
    assert normalise_for_check("A​  B\\u0043") == "A BC"


def test_ordinary_text_still_passes():
    ok = {
        "finhive.route": "openrouter-luna",
        "output.value": "G001 owes AMOUNT_1 over 2 securities",
    }
    assert screen_attributes(_gate(), ok, numeric_ok=lambda k: True) is True


# -- S1: credentials ------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["", "   ", "short", "has space inside key", "abc\x00defgh1234"])
def test_malformed_credentials_give_noop_and_the_log_never_holds_them(bad, caplog):
    env = {"ARIZE_API_KEY": bad + "ZZ", "ARIZE_SPACE_ID": "space-ABCDEFGH1234"}
    if bad.strip() == "":
        env["ARIZE_API_KEY"] = bad
    with caplog.at_level(logging.DEBUG):
        t = build_tracer({"tracing": {"exporter": "arize"}}, _gate(), env)
    assert isinstance(t, NoopTurnTracer)
    assert "ZZ" not in caplog.text and "space-ABC" not in caplog.text


def test_a_windows_carriage_return_is_stripped_and_not_logged(caplog):
    require_module("opentelemetry.sdk")
    env = {"ARIZE_API_KEY": "key-ABCDEFGH1234\r", "ARIZE_SPACE_ID": "space-ABCDEFGH1234\r\n"}
    with caplog.at_level(logging.DEBUG):
        t = build_tracer({"tracing": {"exporter": "arize"}}, _gate(), env)
    assert not isinstance(t, NoopTurnTracer)
    t.shutdown()
    assert "key-ABC" not in caplog.text


def test_the_tracer_itself_rejects_a_malformed_key_without_echoing_it():
    require_module("opentelemetry.sdk")
    from loan_manager.infrastructure.tracing import ArizeTurnTracer

    with pytest.raises(ValueError) as info:
        ArizeTurnTracer(_gate(), api_key="bad key with space", space_id="space-ABCDEFGH1234")
    assert "bad key" not in str(info.value)


def test_an_exporter_build_failure_falls_back_to_noop_and_logs_the_type_only(monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("key-ABCDEFGH1234 leaked in the message")

    monkeypatch.setattr(factory_mod, "ArizeTurnTracer", boom)
    env = {"ARIZE_API_KEY": "key-ABCDEFGH1234", "ARIZE_SPACE_ID": "space-ABCDEFGH1234"}
    with caplog.at_level(logging.DEBUG):
        t = build_tracer({"tracing": {"exporter": "arize"}}, _gate(), env)
    assert isinstance(t, NoopTurnTracer)
    assert "RuntimeError" in caplog.text and "key-ABC" not in caplog.text


# -- S2: a silent endpoint must not freeze the exit ------------------------------------------


def test_flush_and_shutdown_are_bounded_against_an_endpoint_that_never_replies():
    require_module("opentelemetry.exporter.otlp.proto.http.trace_exporter")
    from loan_manager.infrastructure.tracing import ArizeTurnTracer

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept_and_stay_silent():
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                held.append(server.accept()[0])
            except OSError:
                continue

    threading.Thread(target=accept_and_stay_silent, daemon=True).start()
    try:
        tracer = ArizeTurnTracer(
            _gate(),
            api_key="key-ABCDEFGH1234",
            space_id="space-ABCDEFGH1234",
            endpoint=f"http://127.0.0.1:{server.getsockname()[1]}/v1/traces",
        )
        tracer.turn_started("t", "c", {})
        tracer.turn_finished("t", TurnOutcome.ANSWERED, 1, "ok")
        t0 = time.monotonic()
        tracer.flush()
        tracer.shutdown()
        elapsed = time.monotonic() - t0
    finally:
        stop.set()
        for s in held:
            s.close()
        server.close()
    assert elapsed < 6.0


# -- S5: OpenTelemetry tests fail, not skip, in CI ---------------------------------------


def test_missing_module_skips_locally_and_fails_in_ci(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    with pytest.raises(pytest.skip.Exception):
        require_module("no_such_module_for_finhive")
    monkeypatch.setenv("CI", "true")
    try:
        require_module("no_such_module_for_finhive")
    except ImportError:
        return
    except pytest.skip.Exception:
        pytest.fail("a missing module was skipped in CI")
    pytest.fail("no error for a missing module")


def test_otel_packages_are_pinned_in_requirements():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[4] / "requirements.txt").read_text()
    for name in (
        "opentelemetry-sdk==",
        "opentelemetry-exporter-otlp-proto-http==",
        "openinference-semantic-conventions==",
    ):
        assert name in text
    assert not [ln for ln in text.splitlines() if ln.lower().startswith("laya")]
