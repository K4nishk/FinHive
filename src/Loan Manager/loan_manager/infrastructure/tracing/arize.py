"""OpenInference spans over OTLP to Arize AX (US region).

Off unless settings `tracing.exporter = "arize"` (see `factory.build_tracer`).
Reads ARIZE_API_KEY and ARIZE_SPACE_ID from the environment; neither value is
ever logged, stored or put in an exception.

Masking happens at the export boundary: `_MaskingSpanProcessor` checks every
string attribute (span and span-event) of a finished span with the masking
gate before it is handed to the exporter. A span that fails, or that the gate
cannot check, is dropped and counted (`spans_dropped_masking`). Because it sits
on the processor, no code path can set an attribute that skips the check.

OpenTelemetry is imported lazily, so a desktop run with tracing off never
loads it.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from loan_manager.application.agent.llm_router import MaskingGate
from loan_manager.application.interfaces.tracing import AttributeValue
from loan_manager.infrastructure.tracing._base import TurnTracerBase

# US region OTLP/HTTP endpoint for Arize AX. [UNVERIFIED: no network in the
# build lane. Confirm against the Arize AX docs before the first live run.]
ARIZE_OTLP_ENDPOINT = "https://otlp.arize.com/v1/traces"
ARIZE_API_KEY_ENV = "ARIZE_API_KEY"
ARIZE_SPACE_ID_ENV = "ARIZE_SPACE_ID"
DEFAULT_PROJECT = "finhive-loan-manager"
INSTRUMENTATION_NAME = "finhive.ask_finhive"


class _MaskingSpanProcessor:
    """A SpanProcessor that forwards only spans whose strings pass the gate."""

    def __init__(self, inner: Any, gate: MaskingGate, on_drop: Any) -> None:
        self._inner, self._gate, self._on_drop = inner, gate, on_drop

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        self._inner.on_start(span, parent_context)

    def _on_ending(self, span: Any) -> None:
        hook = getattr(self._inner, "_on_ending", None)
        if hook is not None:
            hook(span)

    def on_end(self, span: Any) -> None:
        strings = [v for v in (span.attributes or {}).values() if isinstance(v, str)]
        for event in span.events or ():
            strings.extend(v for v in (event.attributes or {}).values() if isinstance(v, str))
        try:
            self._gate.check([{"content": s} for s in strings])
        except Exception:  # noqa: BLE001 - cannot prove it is masked: drop it
            self._on_drop()
            return
        self._inner.on_end(span)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


class ArizeTurnTracer(TurnTracerBase):
    def __init__(
        self,
        gate: MaskingGate,
        *,
        api_key: str | None = None,
        space_id: str | None = None,
        project: str = DEFAULT_PROJECT,
        exporter: Any = None,
        endpoint: str = ARIZE_OTLP_ENDPOINT,
    ) -> None:
        """Pass `exporter` (any OTel SpanExporter) in tests; the real OTLP
        exporter is built only when none is given, from `api_key`/`space_id`."""
        super().__init__()
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

        if exporter is None:
            if not api_key or not space_id:
                raise ValueError("ARIZE_API_KEY and ARIZE_SPACE_ID are required")
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter(
                endpoint=endpoint, headers={"space_id": space_id, "api_key": api_key}
            )
            inner: Any = BatchSpanProcessor(exporter)
        else:
            inner = SimpleSpanProcessor(exporter)

        self._trace = trace
        self._provider = TracerProvider(
            resource=Resource.create(
                {
                    "service.name": "finhive-loan-manager",
                    "openinference.project.name": project,
                    "model_id": project,
                }
            )
        )
        self._provider.add_span_processor(_MaskingSpanProcessor(inner, gate, self._count_drop))
        self._tracer = self._provider.get_tracer(INSTRUMENTATION_NAME)
        self._down = False

    def _count_drop(self) -> None:
        self.counters["spans_dropped_masking"] += 1

    def _context(self, parent: Any) -> Any:
        return None if parent is None else self._trace.set_span_in_context(parent)

    def _open(self, name, attributes, parent):
        return self._tracer.start_span(
            name, context=self._context(parent), attributes=dict(attributes)
        )

    def _close(self, handle, attributes) -> None:
        handle.set_attributes(dict(attributes))
        handle.end()

    def _instant(self, name, attributes, parent, duration_ms=0.0, events=()):
        end_ns = time.time_ns()
        start_ns = end_ns - int(max(duration_ms, 0.0) * 1_000_000)
        span = self._tracer.start_span(
            name, context=self._context(parent), attributes=dict(attributes), start_time=start_ns
        )
        for event_name, event_attrs in events:
            span.add_event(event_name, dict(event_attrs))
        span.end(end_time=end_ns)

    def _thought(self, parent, attributes: Mapping[str, AttributeValue]) -> None:
        parent.add_event("thought", dict(attributes))

    def flush(self, timeout_ms: int = 5000) -> None:
        if not self._down:
            self._safely(lambda: self._provider.force_flush(timeout_ms))

    def shutdown(self) -> None:
        if not self._down:
            self._down = True
            self._safely(self._provider.shutdown)
