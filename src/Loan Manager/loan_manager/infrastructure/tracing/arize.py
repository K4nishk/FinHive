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

import re
import time
from collections.abc import Mapping
from typing import Any

from loan_manager.application.agent.llm_router import MaskingGate
from loan_manager.application.interfaces.tracing import AttributeValue
from loan_manager.infrastructure.tracing._base import TurnTracerBase, numeric_allowed
from loan_manager.infrastructure.tracing.masking import screen_attributes

# US region OTLP/HTTP endpoint for Arize AX. [UNVERIFIED: no network in the
# build lane. Confirm against the Arize AX docs before the first live run.]
ARIZE_OTLP_ENDPOINT = "https://otlp.arize.com/v1/traces"
# Credentials are stripped, then must match this. A trailing \r from a Windows
# .env, spaces or any other stray character fails here, so a value never
# reaches an exporter error message or the log.
CREDENTIAL_RE = re.compile(r"[A-Za-z0-9_\-+/=.:]{8,512}")
EXPORT_TIMEOUT_S = 2
FLUSH_MAX_MS = 3000


def clean_credential(value: str | None) -> str | None:
    """The stripped value when it is well-formed, else None. Never logs it."""
    text = (value or "").strip()
    return text if CREDENTIAL_RE.fullmatch(text) else None


ARIZE_API_KEY_ENV = "ARIZE_API_KEY"
ARIZE_SPACE_ID_ENV = "ARIZE_SPACE_ID"
DEFAULT_PROJECT = "finhive-loan-manager"
INSTRUMENTATION_NAME = "finhive.ask_finhive"


# The OTel SDK (1.45+) adds a random `service.instance.id` to every resource.
# FinHive does not set it. Its hex digits can read as an amount to the gate
# ("5e05" is 5e5 = 500000), which dropped every span of about 1 start in 60.
# It is exempt from the screen by this exact key AND a full match of a
# canonical lower-case version-4 UUID; any other value stays screened.
_SDK_INSTANCE_ID_KEY = "service.instance.id"
_UUID4_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def _is_sdk_instance_id(key: str, value: Any) -> bool:
    return (
        key == _SDK_INSTANCE_ID_KEY and isinstance(value, str) and bool(_UUID4_RE.fullmatch(value))
    )


def _numeric_ok(key: str) -> bool:
    """Numbers are allowed under the base tracer's keys; an event or resource
    prefix is stripped first. Resource attributes are all strings or ints we set."""
    return numeric_allowed(key.removeprefix("event."))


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
        """Second check, on the clipped values, over everything the span holds:
        name, status text, keys, values, events and resource."""
        attrs: dict[str, Any] = dict(span.attributes or {})
        names = [span.name]
        status = getattr(span, "status", None)
        if status is not None and getattr(status, "description", None):
            names.append(status.description)
        for event in span.events or ():
            names.append(event.name)
            attrs.update({f"event.{k}": v for k, v in (event.attributes or {}).items()})
        resource = getattr(span, "resource", None)
        if resource is not None:
            attrs.update(
                {
                    f"resource.{k}": v
                    for k, v in resource.attributes.items()
                    if not _is_sdk_instance_id(k, v)
                }
            )
        if not screen_attributes(self._gate, attrs, names=names, numeric_ok=_numeric_ok):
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
        super().__init__(gate)
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

        if exporter is None:
            api_key, space_id = clean_credential(api_key), clean_credential(space_id)
            if not api_key or not space_id:
                raise ValueError("ARIZE_API_KEY and ARIZE_SPACE_ID are missing or malformed")
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter(
                endpoint=endpoint,
                headers={"space_id": space_id, "api_key": api_key},
                timeout=EXPORT_TIMEOUT_S,
            )
            inner: Any = BatchSpanProcessor(exporter, export_timeout_millis=EXPORT_TIMEOUT_S * 1000)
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
            self._safely(lambda: self._provider.force_flush(min(timeout_ms, FLUSH_MAX_MS)))

    def shutdown(self) -> None:
        if not self._down:
            self._down = True
            self._safely(self._provider.shutdown)
