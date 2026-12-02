"""Wave 0 contract: what leaves the machine as a trace, and in what form.

Target path: src/Loan Manager/loan_manager/application/interfaces/tracing.py
Built by: lane G. Used by: the agent graph (lane F) and the eval command.

Implementations:
- NoopTurnTracer: the default. Exports nothing.
- RecordingTurnTracer: keeps spans in memory, for tests.
- ArizeTurnTracer: OpenInference spans over OTLP to Arize AX (US region).
  Reads ARIZE_API_KEY and ARIZE_SPACE_ID from the environment. Off unless
  settings `tracing.exporter = "arize"`.

Rules every implementation must keep:
1. Every string attribute passes MaskingGate.check before export. A failure
   drops that span and records a counter, and the turn carries on.
2. The FINAL event's text is rehydrated for the person reading it, so it holds
   real names. It is NEVER exported. Export `answer_tokenised` instead.
3. Span names are fixed: "turn", "model_call", "tool_step", "judge_verdict".
4. Model-call spans carry the route, tier, model, token counts and latency.
   Message bodies are exported tokenised only.
5. A test scans every exported span for the demo ledger's names and amounts
   and fails on any match (the span-scan test).
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from loan_manager.application.agent.graph.contract import StepVerdict
from loan_manager.application.agent.llm_router import RoutedCompletion
from loan_manager.application.agent.trace import TraceEvent, TurnOutcome

AttributeValue = str | int | float | bool


class TurnTracer(Protocol):
    def turn_started(
        self, turn_id: str, conversation_id: str, attributes: Mapping[str, AttributeValue]
    ) -> None: ...

    def model_call(self, turn_id: str, step: int, routed: RoutedCompletion) -> None: ...

    def event(self, turn_id: str, event: TraceEvent) -> None:
        """Non-final events only. They are tokenised already (trace.py)."""
        ...

    def verdict(self, turn_id: str, step: int, verdict: StepVerdict) -> None: ...

    def turn_finished(
        self, turn_id: str, outcome: TurnOutcome, step_count: int, answer_tokenised: str
    ) -> None: ...
