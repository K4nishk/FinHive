"""The default tracer: exports nothing and costs nothing."""

from __future__ import annotations

from collections.abc import Mapping

from loan_manager.application.agent.graph.contract import StepVerdict
from loan_manager.application.agent.llm_router import RoutedCompletion
from loan_manager.application.agent.trace import TraceEvent, TurnOutcome
from loan_manager.application.interfaces.tracing import AttributeValue


class NoopTurnTracer:
    def turn_started(
        self, turn_id: str, conversation_id: str, attributes: Mapping[str, AttributeValue]
    ) -> None:
        return None

    def model_call(self, turn_id: str, step: int, routed: RoutedCompletion) -> None:
        return None

    def event(self, turn_id: str, event: TraceEvent) -> None:
        return None

    def verdict(self, turn_id: str, step: int, verdict: StepVerdict) -> None:
        return None

    def turn_finished(
        self, turn_id: str, outcome: TurnOutcome, step_count: int, answer_tokenised: str
    ) -> None:
        return None

    def record_quality(self, turn_id: str, scores: Mapping[str, AttributeValue]) -> None:
        return None

    def flush(self, timeout_ms: int = 5000) -> None:
        return None

    def shutdown(self) -> None:
        return None
