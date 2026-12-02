from __future__ import annotations

import atexit

import pytest
from loan_manager.infrastructure.tracing import (
    ArizeTurnTracer,
    NoopTurnTracer,
    build_tracer,
    factory,
    install_tracing,
)

from tests.unit.infrastructure.tracing.demo_turn import ledger_gate
from tests.unit.infrastructure.tracing.otel import require_module

ENV = {"ARIZE_API_KEY": "key-ABCDEFGH1234", "ARIZE_SPACE_ID": "space-ABCDEFGH1234"}


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"tracing": {}},
        {"tracing": {"exporter": "none"}},
        {"tracing": {"exporter": "ARIZE"}},
        {"tracing": "arize"},
    ],
)
def test_off_unless_exporter_is_exactly_arize(settings):
    assert isinstance(build_tracer(settings, ledger_gate(), ENV), NoopTurnTracer)


def test_arize_without_credentials_is_off_not_an_error():
    s = {"tracing": {"exporter": "arize"}}
    assert isinstance(build_tracer(s, ledger_gate(), {}), NoopTurnTracer)
    assert isinstance(
        build_tracer(s, ledger_gate(), {"ARIZE_API_KEY": "key-ABCDEFGH1234"}), NoopTurnTracer
    )


def test_arize_with_credentials_builds_the_arize_tracer_without_calling_out():
    require_module("opentelemetry.sdk")
    t = build_tracer({"tracing": {"exporter": "arize"}}, ledger_gate(), ENV)
    assert isinstance(t, ArizeTurnTracer)
    t.shutdown()


def test_install_registers_one_exit_flush_per_tracer(monkeypatch):
    calls = []
    monkeypatch.setattr(atexit, "register", lambda fn: calls.append(fn))

    class Spy(NoopTurnTracer):
        flushed = shut = 0

        def flush(self, timeout_ms=5000):
            Spy.flushed += 1

        def shutdown(self):
            Spy.shut += 1

    spy = Spy()
    install_tracing(spy)
    install_tracing(spy)
    assert len(calls) == 1
    calls[0]()  # what the interpreter does on exit
    assert (Spy.flushed, Spy.shut) == (1, 1)
    factory._registered.clear()
