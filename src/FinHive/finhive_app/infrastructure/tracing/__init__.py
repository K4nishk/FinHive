"""Tracing for Ask FinHive turns (GH #75, ARB D-19 item 12).

`NoopTurnTracer` is the default. `RecordingTurnTracer` keeps spans for tests.
`ArizeTurnTracer` exports OpenInference spans to Arize AX, and only when
settings `tracing.exporter` is "arize". The contract is
`application/interfaces/tracing.py`.
"""

from __future__ import annotations

from finhive_app.infrastructure.tracing.arize import ArizeTurnTracer
from finhive_app.infrastructure.tracing.factory import build_tracer, install_tracing
from finhive_app.infrastructure.tracing.masking import PatternMaskingGate
from finhive_app.infrastructure.tracing.noop import NoopTurnTracer
from finhive_app.infrastructure.tracing.recording import RecordedSpan, RecordingTurnTracer

__all__ = [
    "ArizeTurnTracer",
    "NoopTurnTracer",
    "PatternMaskingGate",
    "RecordedSpan",
    "RecordingTurnTracer",
    "build_tracer",
    "install_tracing",
]
