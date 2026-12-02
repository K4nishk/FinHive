"""Shared turn-to-span logic. Recording and Arize tracers differ only in where
a finished span goes, so what a span holds is decided once, here.

Attribute names follow the OpenInference semantic conventions (the same
strings `openinference.semconv.trace` defines; a test compares them when that
package is installed). Nothing here raises into the caller: a tracer failure
is counted and the turn carries on (ASI08).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from loan_manager.application.agent.graph.contract import StepVerdict
from loan_manager.application.agent.llm_router import RoutedCompletion
from loan_manager.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from loan_manager.application.interfaces.tracing import AttributeValue

SPAN_TURN = "turn"
SPAN_MODEL_CALL = "model_call"
SPAN_TOOL_STEP = "tool_step"
SPAN_JUDGE_VERDICT = "judge_verdict"
SPAN_NAMES = (SPAN_TURN, SPAN_MODEL_CALL, SPAN_TOOL_STEP, SPAN_JUDGE_VERDICT)

# OpenInference conventions.
SPAN_KIND = "openinference.span.kind"
KIND_AGENT, KIND_LLM, KIND_TOOL, KIND_EVALUATOR = "AGENT", "LLM", "TOOL", "EVALUATOR"
INPUT_VALUE, OUTPUT_VALUE = "input.value", "output.value"
SESSION_ID = "session.id"
LLM_MODEL_NAME = "llm.model_name"
LLM_TOKENS_PROMPT = "llm.token_count.prompt"
LLM_TOKENS_COMPLETION = "llm.token_count.completion"
LLM_TOKENS_TOTAL = "llm.token_count.total"
TOOL_NAME = "tool.name"
_TOOL_CALL = "llm.output_messages.0.message.tool_calls.{i}.tool_call.function.{f}"

MAX_ATTR_CHARS = 8000


class _Handle:
    """Opaque to the base class; each tracer returns its own."""


def _clip(text: str) -> str:
    return text if len(text) <= MAX_ATTR_CHARS else text[:MAX_ATTR_CHARS] + "...[clipped]"


def _json(payload: Mapping[str, Any]) -> str:
    return _clip(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str))


class TurnTracerBase:
    """Subclasses supply `_open`, `_close` and `_instant`."""

    def __init__(self) -> None:
        self._roots: dict[str, Any] = {}
        self._quality: dict[str, dict[str, AttributeValue]] = {}
        self.counters: dict[str, int] = {
            "spans_dropped_masking": 0,
            "tracer_errors": 0,
            "final_events_ignored": 0,
        }

    # -- subclass hooks ------------------------------------------------------
    def _open(self, name: str, attributes: dict[str, AttributeValue], parent: Any) -> Any:
        raise NotImplementedError

    def _close(self, handle: Any, attributes: dict[str, AttributeValue]) -> None:
        raise NotImplementedError

    def _instant(
        self,
        name: str,
        attributes: dict[str, AttributeValue],
        parent: Any,
        duration_ms: float = 0.0,
        events: tuple[tuple[str, dict[str, AttributeValue]], ...] = (),
    ) -> None:
        raise NotImplementedError

    # -- failure handling ----------------------------------------------------
    def _safely(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001 - a tracer never fails a turn; no text is kept
            self.counters["tracer_errors"] += 1

    # -- TurnTracer ----------------------------------------------------------
    def turn_started(
        self, turn_id: str, conversation_id: str, attributes: Mapping[str, AttributeValue]
    ) -> None:
        def run() -> None:
            attrs: dict[str, AttributeValue] = {
                SPAN_KIND: KIND_AGENT,
                SESSION_ID: conversation_id,
                "finhive.turn_id": turn_id,
            }
            attrs.update(attributes)
            self._roots[turn_id] = self._open(SPAN_TURN, attrs, None)

        self._safely(run)

    def model_call(self, turn_id: str, step: int, routed: RoutedCompletion) -> None:
        def run() -> None:
            completion, usage = routed.completion, routed.completion.usage
            attrs: dict[str, AttributeValue] = {
                SPAN_KIND: KIND_LLM,
                "finhive.step": step,
                "finhive.route": routed.route,
                "finhive.tier": routed.tier.value,
                "finhive.fell_back": routed.fell_back,
                "finhive.from_cloud": routed.from_cloud,
                "finhive.latency_ms": float(usage.latency_ms),
                "finhive.finish_reason": completion.finish_reason,
                LLM_MODEL_NAME: completion.model,
            }
            if routed.fallback_reason:
                attrs["finhive.fallback_reason"] = routed.fallback_reason
            if usage.prompt_tokens is not None:
                attrs[LLM_TOKENS_PROMPT] = usage.prompt_tokens
            if usage.completion_tokens is not None:
                attrs[LLM_TOKENS_COMPLETION] = usage.completion_tokens
            if usage.prompt_tokens is not None and usage.completion_tokens is not None:
                attrs[LLM_TOKENS_TOTAL] = usage.prompt_tokens + usage.completion_tokens
            if usage.cost_usd is not None:  # a Decimal travels as text, never a float
                attrs["finhive.cost_usd"] = format(usage.cost_usd, "f")
            if completion.content:
                attrs[OUTPUT_VALUE] = _clip(completion.content)
            for i, call in enumerate(completion.tool_calls):
                attrs[_TOOL_CALL.format(i=i, f="name")] = call.name
                attrs[_TOOL_CALL.format(i=i, f="arguments")] = _clip(call.arguments)
            self._instant(SPAN_MODEL_CALL, attrs, self._roots.get(turn_id), float(usage.latency_ms))

        self._safely(run)

    def event(self, turn_id: str, event: TraceEvent) -> None:
        def run() -> None:
            if event.kind is TraceKind.FINAL:
                # Rule 2: the final text is rehydrated. It never leaves.
                self.counters["final_events_ignored"] += 1
                return
            parent = self._roots.get(turn_id)
            if event.kind is TraceKind.THOUGHT:
                self._add_thought(parent, event)
                return
            attrs: dict[str, AttributeValue] = {
                SPAN_KIND: KIND_TOOL,
                "finhive.event_kind": event.kind.value,
                "finhive.step": event.step,
            }
            if event.tool:
                attrs[TOOL_NAME] = event.tool
            if event.kind is TraceKind.ACTION:
                attrs[INPUT_VALUE] = _clip(event.text)
            else:
                body = _json(event.payload) if event.payload is not None else _clip(event.text)
                attrs[OUTPUT_VALUE] = body
            self._instant(SPAN_TOOL_STEP, attrs, parent)

        self._safely(run)

    def _add_thought(self, parent: Any, event: TraceEvent) -> None:
        """A thought is a span event on the turn, not a span of its own
        (span names are fixed)."""
        if parent is None:
            return
        self._thought(parent, {"finhive.step": event.step, "text": _clip(event.text)})

    def _thought(self, parent: Any, attributes: dict[str, AttributeValue]) -> None:
        raise NotImplementedError

    def verdict(self, turn_id: str, step: int, verdict: StepVerdict) -> None:
        def run() -> None:
            attrs: dict[str, AttributeValue] = {
                SPAN_KIND: KIND_EVALUATOR,
                "finhive.step": step,
                "finhive.judge.name": verdict.judge,
                "finhive.judge.mode": verdict.mode.value,
                "finhive.judge.valid_probability": float(verdict.valid_probability),
                "finhive.judge.abstained": verdict.abstained,
                "finhive.latency_ms": float(verdict.latency_ms),
            }
            for label, value in verdict.labels.items():
                attrs[f"finhive.judge.label.{label}"] = float(value)
            self._instant(
                SPAN_JUDGE_VERDICT, attrs, self._roots.get(turn_id), float(verdict.latency_ms)
            )

        self._safely(run)

    def record_quality(self, turn_id: str, scores: Mapping[str, AttributeValue]) -> None:
        """Quality metrics (groundedness and so on) as attributes of the turn
        span. Call before `turn_finished`. Keys are prefixed `finhive.quality.`.
        This extends the wave 0 protocol; it is logged in the notes file."""

        def run() -> None:
            bucket = self._quality.setdefault(turn_id, {})
            for key, value in scores.items():
                bucket[f"finhive.quality.{key}"] = value

        self._safely(run)

    def turn_finished(
        self, turn_id: str, outcome: TurnOutcome, step_count: int, answer_tokenised: str
    ) -> None:
        def run() -> None:
            root = self._roots.pop(turn_id, None)
            quality = self._quality.pop(turn_id, {})
            if root is None:
                return
            attrs: dict[str, AttributeValue] = {
                "finhive.outcome": outcome.value,
                "finhive.step_count": step_count,
                OUTPUT_VALUE: _clip(answer_tokenised),  # tokenised, never rehydrated
            }
            attrs.update(quality)
            self._close(root, attrs)

        self._safely(run)
