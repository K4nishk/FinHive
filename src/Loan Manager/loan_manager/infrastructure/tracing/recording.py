"""A tracer that keeps finished spans in memory, for tests and the span scan."""

from __future__ import annotations

from dataclasses import dataclass, field

from loan_manager.application.agent.llm_router import MaskingGate
from loan_manager.application.interfaces.tracing import AttributeValue
from loan_manager.infrastructure.tracing._base import SPAN_TURN, TurnTracerBase


@dataclass
class RecordedSpan:
    name: str
    attributes: dict[str, AttributeValue]
    parent: RecordedSpan | None = None
    duration_ms: float = 0.0
    events: list[tuple[str, dict[str, AttributeValue]]] = field(default_factory=list)

    def all_strings(self) -> list[str]:
        out = [v for v in self.attributes.values() if isinstance(v, str)]
        for _name, attrs in self.events:
            out.extend(v for v in attrs.values() if isinstance(v, str))
        return out


class RecordingTurnTracer(TurnTracerBase):
    """Applies the same masking rule as the Arize tracer: a span with any
    string attribute the gate rejects is dropped and counted."""

    def __init__(self, gate: MaskingGate) -> None:
        super().__init__()
        self._gate = gate
        self.spans: list[RecordedSpan] = []

    def _passes(self, span: RecordedSpan) -> bool:
        try:
            self._gate.check([{"content": s} for s in span.all_strings()])
        except Exception:  # noqa: BLE001 - any failure to prove it is masked drops the span
            self.counters["spans_dropped_masking"] += 1
            return False
        return True

    def _open(self, name, attributes, parent):
        return RecordedSpan(name, dict(attributes), parent)

    def _close(self, handle: RecordedSpan, attributes) -> None:
        handle.attributes.update(attributes)
        if self._passes(handle):
            self.spans.append(handle)

    def _instant(self, name, attributes, parent, duration_ms=0.0, events=()):
        span = RecordedSpan(name, dict(attributes), parent, duration_ms, list(events))
        if self._passes(span):
            self.spans.append(span)

    def _thought(self, parent: RecordedSpan, attributes) -> None:
        parent.events.append(("thought", dict(attributes)))

    def flush(self, timeout_ms: int = 5000) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def named(self, name: str) -> list[RecordedSpan]:
        return [s for s in self.spans if s.name == name]

    @property
    def turn_spans(self) -> list[RecordedSpan]:
        return self.named(SPAN_TURN)
