"""Tracing for Ask FinHive turns (GH #75, ARB D-19 item 12).

`NoopTurnTracer` is the default. `RecordingTurnTracer` keeps spans for tests.
`ArizeTurnTracer` exports OpenInference spans to Arize AX, and only when
settings `tracing.exporter` is "arize". The contract is
`application/interfaces/tracing.py`.
"""

from __future__ import annotations

from loan_manager.infrastructure.tracing.arize import ArizeTurnTracer
from loan_manager.infrastructure.tracing.factory import build_tracer, install_tracing
from loan_manager.infrastructure.tracing.masking import PatternMaskingGate
from loan_manager.infrastructure.tracing.noop import NoopTurnTracer
from loan_manager.infrastructure.tracing.recording import RecordedSpan, RecordingTurnTracer

__all__ = [
    "ArizeTurnTracer",
    "NoopTurnTracer",
    "PatternMaskingGate",
    "RecordedSpan",
    "RecordingTurnTracer",
    "build_tracer",
    "install_tracing",
]
