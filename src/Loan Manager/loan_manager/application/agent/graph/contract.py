"""Wave 0 contract: one Ask FinHive turn as a LangGraph graph.

Target path: src/Loan Manager/loan_manager/application/agent/graph/contract.py
Built by: lane F (the graph). Lane G builds the StepJudge (Laya) and the tracer
against the names below, with a fake graph, so neither lane waits for the other.

The graph replaces the hand-written loop in use_cases/agent/run_agent_turn.py and
keeps its public shape: `execute(conversation, user_text, emit) -> TurnResult`,
plus the caller's `Principal`. Everything the loop already guarantees stays:
tokenised text only in every non-final event, MAX_STEPS, the rejection budget,
READ turns never offered PROPOSE tools, and the grounding check on the answer.

Nodes, in order (fixed; no node is chosen by the model):

    guard_input  prompt length, unknown tokens, conversation budget, tokenise
    choose       ask LLMRouter for the next step: a tool call, or final text
    judge_step   StepJudge verdict on a proposed tool call (shadow: record only)
    act          validate args, detokenise, role check, run the tool, observe
    answer       the model's final text
    ground       faithfulness check (grounding.py); unsupported facts end the
                 turn as INCOMPLETE_ANSWER
    finish       FINAL event, TurnRecorder, TurnResult

Edges:

    guard_input -> choose | finish (rejected input)
    choose      -> judge_step (tool call) | answer (text) | finish (LLM error)
    judge_step  -> act                      (shadow mode)
    judge_step  -> act | choose | finish    (gate mode, later: by verdict)
    act         -> choose (step < MAX_STEPS) | finish (budget used)
    answer      -> ground -> finish

No LangGraph checkpointer. State lives for one turn. History comes from
Conversation.turns, which the existing encrypted agent-turn store keeps.
"""
from __future__ import annotations

import operator
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Annotated, Any, Protocol, TypedDict

from loan_manager.application.agent.trace import TraceEvent, TurnOutcome
from loan_manager.application.interfaces.identity import Principal

NODES: tuple[str, ...] = (
    "guard_input", "choose", "judge_step", "act", "answer", "ground", "finish",
)


class JudgeMode(str, Enum):
    SHADOW = "shadow"  # the verdict is recorded and never changes the turn
    GATE = "gate"  # later: a low or abstained verdict stops or retries the step


@dataclass(frozen=True)
class ProposedStep:
    """What the judge sees. All text is tokenised (B001, AMOUNT_1)."""

    turn_id: str
    step: int
    tool: str
    tool_mode: str  # "read" or "propose"
    arguments_tokenised: str  # the raw JSON the model sent
    question_tokenised: str
    prior_observations_tokenised: tuple[str, ...] = ()


@dataclass(frozen=True)
class StepVerdict:
    valid_probability: float  # calibrated, 0.0 to 1.0
    abstained: bool  # Laya's abstain flag
    mode: JudgeMode
    judge: str  # for example "laya-0.5/reader-0.8b"
    latency_ms: float
    labels: dict[str, float] = field(default_factory=dict)  # per typed question


class StepJudge(Protocol):
    def judge(self, step: ProposedStep) -> StepVerdict: ...


def _merge_dicts(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    return {**left, **right}


class AgentState(TypedDict, total=False):
    """One turn's state. Nodes return partial updates, never mutate it. Every list
    key has an append reducer (so a node returns only what it adds); the dict
    key merges. The keys below the first block were added by lane F (#74)."""

    turn_id: str
    principal: Principal
    question_tokenised: str
    messages: Annotated[list[dict[str, Any]], operator.add]
    step: int
    rejections: int
    proposals: int
    verdicts: Annotated[list[StepVerdict], operator.add]
    routes_used: Annotated[list[str], operator.add]  # RoutedCompletion.route per model call
    answer_tokenised: str | None
    outcome: TurnOutcome | None
    # Added by lane F:
    pending_calls: tuple[Any, ...]  # the tool calls the last completion asked for
    completions: Annotated[list[Any], operator.add]  # llm_port.Completion, for the recorder
    events: Annotated[list[TraceEvent], operator.add]
    call_hashes: Annotated[list[str], operator.add]  # loop detection: tool + arguments
    proposal_keys: Annotated[dict[str, Any], _merge_dicts]  # idempotency key -> observation
    read_results: Annotated[dict[str, Any], _merge_dicts]  # validated READ call -> result
    answered_by: dict[str, Any] | None  # model, route, from_cloud, fell_back
    text: str  # the text the person sees


class TurnRunner(Protocol):
    """What the Ask FinHive tab (and later POST /api/agent/stream) calls."""

    def execute(
        self,
        conversation: Any,  # use_cases.agent.run_agent_turn.Conversation
        user_text: str,
        principal: Principal,
        emit: Callable[[TraceEvent], None] = ...,
    ) -> Any: ...  # use_cases.agent.run_agent_turn.TurnResult
