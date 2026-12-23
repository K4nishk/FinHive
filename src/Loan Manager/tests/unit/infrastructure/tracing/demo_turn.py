"""A real demo turn, for the tracer tests.

Runs the smoke-001 cassette through the real `RunAgentTurn` on the eval book,
then replays what the graph would hand a tracer. The FINAL event of that turn
holds the rehydrated answer: a real group name and a rupee amount.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from loan_manager.application.agent.graph.contract import JudgeMode, StepVerdict
from loan_manager.application.agent.llm_router import RoutedCompletion, RouteTier
from loan_manager.application.agent.trace import TraceKind
from loan_manager.application.interfaces.tracing import TurnTracer
from loan_manager.infrastructure.tracing.masking import PatternMaskingGate

from tests.evals.fixture import ALL_SECURITIES
from tests.evals.harness import CaseRun, cassette_path, load_cassette, replay_llm, run_case
from tests.evals.schema import load_cases


def ledger_names() -> tuple[str, ...]:
    out: set[str] = set()
    for security in ALL_SECURITIES:
        out.update(
            v
            for v in (
                security.borrower_name,
                security.borrower_group,
                security.depositor_name,
                security.depositor_group,
            )
            if v
        )
    return tuple(sorted(out))


def ledger_amounts() -> tuple[int, ...]:
    return tuple(sorted({int(security.amount) for security in ALL_SECURITIES}))


def ledger_gate() -> PatternMaskingGate:
    return PatternMaskingGate(ledger_names(), ledger_amounts())


@dataclass
class DemoTurn:
    run: CaseRun
    question_tokenised: str
    answer_tokenised: str
    final_text: str  # rehydrated: real name and amount


def run_demo_turn(case_id: str = "smoke-001") -> DemoTurn:
    case = next(c for c in load_cases() if c.id == case_id)
    cassette = load_cassette(cassette_path(case_id))
    run = run_case(case, replay_llm(cassette), expected_completions=len(cassette.completions))
    user = next(m for m in run.requests[0] if m["role"] == "user")
    answer = run.completions[-1].content or ""
    return DemoTurn(run, str(user["content"]), answer, run.raw_final)


def export_turn(tracer: TurnTracer, demo: DemoTurn, turn_id: str = "turn-1") -> None:
    """Hand the tracer what the graph would: start, each model call, each
    event (the FINAL one too: the tracer must ignore it), a verdict, finish."""
    tracer.turn_started(turn_id, "conv-1", {"input.value": demo.question_tokenised})
    for step, completion in enumerate(demo.run.completions, start=1):
        tracer.model_call(
            turn_id,
            step,
            RoutedCompletion(completion, "openrouter-luna", RouteTier.PRIMARY, False),
        )
    for event in demo.run.events:
        tracer.event(turn_id, event)
    tracer.verdict(
        turn_id, 1, StepVerdict(0.93, False, JudgeMode.SHADOW, "laya/test", 4.0, {"q": 0.93})
    )
    last = next(e for e in reversed(demo.run.events) if e.kind is TraceKind.FINAL)
    tracer.turn_finished(turn_id, last.outcome, demo.run.result.step_count, demo.answer_tokenised)


def all_strings(spans: Iterable) -> list[tuple[str, str, str]]:
    """(span name, attribute key, value) for every string attribute and span-event string."""
    out = []
    for span in spans:
        for key, value in span.attributes.items():
            if isinstance(value, str):
                out.append((span.name, key, value))
        for ev_name, attrs in span.events:
            for key, value in attrs.items():
                if isinstance(value, str):
                    out.append((span.name, f"{ev_name}.{key}", value))
    return out
