"""RunAgentTurn -- one user question through the bounded agent graph (KCH-239,
rebuilt as a LangGraph StateGraph in #74).

The graph lives in `application/agent/graph/turn_graph.py`; this use case
builds a turn's state, runs it, and returns the `TurnResult`. The tokeniser
(KCH-238) and the tool registries (KCH-235/237/243) meet the model only through
an `LLMRouter`, whose `MaskingGate` runs before every route:

  user text --tokenise_prompt--> [system, last HISTORY_TURNS answered turns,
  this turn] --MaskingGate--> router --tool calls--> role check -> detokenise
  -> parse_args -> handler -> tokenise_observation -> delimiter-wrapped tool
  message -> ... -> final text --grounding--> --rehydrate--> the human.

Guarantees, each pinned by `tests/unit/application/agent/test_run_agent_turn.py`
and `test_turn_graph.py`:
  - at most MAX_STEPS model calls per turn; the sixth answer that is still a
    tool call ends in `budget_exhausted`, never a truncated answer (the
    sixth step's tool calls DO run -- accepted ruling, REVIEW REQUIRED);
  - the masking gate runs on the WHOLE outbound body before every send, so a
    body that would leak is never sent and the session recovers next turn;
  - a tool call that fails validation is answered with a scrubbed
    `INVALID_ARGS` observation (field and rule names only, never the value);
    the third rejection in one turn ends it (`validation_exhausted`);
  - the same tool with the same arguments twice in one turn ends it
    (`loop_detected`);
  - only ANSWERED turns enter history; a failed turn leaves none of its
    messages behind, and history is trimmed by whole turns;
  - exactly one FINAL trace event and one recorder call per `execute`, on
    every path.

An unexpected exception from a tool handler ends the turn as
`internal_error` with fixed text (its message can carry names); the FINAL
event and the recorder call still happen.
"""
from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from loan_manager.application.agent.graph.contract import AgentState, StepJudge
from loan_manager.application.agent.graph.turn_graph import (  # noqa: F401 - re-exported
    HISTORY_TURNS,
    MAX_PROMPT_CHARS,
    MAX_STEPS,
    MAX_VALIDATION_RETRIES,
    OUTCOME_TEXT,
    AgentTurnGraph,
    TurnContext,
    amount_arg_is_not_a_token,
)
from loan_manager.application.agent.llm_port import LLMPort
from loan_manager.application.agent.llm_router import (
    LLMRouter,
    PersonLimit,
    RoutingLLM,
    TokenMapGate,
)
from loan_manager.application.agent.tokeniser import TokenMap
from loan_manager.application.agent.tool_registry import (  # noqa: F401 - re-exported
    TOOL_SPECS,
    ToolMode,
    ToolRegistry,
)
from loan_manager.application.agent.trace import TraceEvent, TurnOutcome
from loan_manager.application.interfaces.identity import Principal
from loan_manager.application.interfaces.turn_recorder import (
    NullTurnRecorder,
    TurnRecorder,
)

# Names the existing tests (and the tab) know this module by.
_OUTCOME_TEXT = OUTCOME_TEXT
_amount_arg_is_not_a_token = amount_arg_is_not_a_token


@dataclass
class Conversation:
    """One chat session: its own `TokenMap` (a token means the same thing
    for the whole session), the answered turns kept as history, and a
    `closed` flag set when the token budget ran out."""

    conversation_id: str
    token_map: TokenMap
    turns: list[list[dict[str, Any]]] = field(default_factory=list)
    closed: bool = False


@dataclass(frozen=True)
class TurnResult:
    """`answered_by` / `via_cloud` label a cloud answer in the tab (ARB D-18
    item 4). `spend_fraction` is month-to-date spend over the monthly cap, or
    None when no spend meter is wired."""

    outcome: TurnOutcome
    text: str
    turn_id: str
    step_count: int
    answered_by: str | None = None
    via_cloud: bool = False
    spend_fraction: Decimal | None = None
    # set when the outcome is DAILY_CAP_REACHED: the tab names the cap
    daily_call_cap: int | None = None
    # set with it by the hosted web: whose limit it was, "person" (Q204) or "deployment"
    daily_cap_scope: str | None = None


def _noop(event: TraceEvent) -> None:
    return None


def _default_new_id() -> str:
    return uuid.uuid4().hex


class RunAgentTurn:
    def __init__(
        self,
        llm: LLMPort | LLMRouter,
        read_registry: ToolRegistry,
        propose_registry_for: Callable[..., ToolRegistry],
        *,
        recorder: TurnRecorder | None = None,
        judge: StepJudge | None = None,
        new_id: Callable[[], str] = _default_new_id,
        monotonic: Callable[[], float] = time.monotonic,
        time_budget_s: float | None = None,
        person_daily_call_cap: int | None = None,
    ) -> None:
        # A bare LLMPort (the recorded fakes) becomes a one-route router, so
        # there is exactly one path to a model and it always passes a gate.
        self._router: Any = llm if hasattr(llm, "with_gate") else RoutingLLM.single(llm)  # type: ignore[arg-type]
        self._llm = llm
        self._read_registry = read_registry
        self._propose_registry_for = propose_registry_for
        self._recorder: TurnRecorder = recorder or NullTurnRecorder()
        self._new_id = new_id
        self._monotonic = monotonic
        self._time_budget_s = time_budget_s
        self._person_daily_call_cap = person_daily_call_cap
        self._graph = AgentTurnGraph(
            read_registry,
            propose_registry_for,
            judge=judge,
            recorder=self._recorder,
            monotonic=monotonic,
            time_budget_s=time_budget_s,
        )

    def execute(
        self,
        conversation: Conversation,
        user_text: str,
        principal: Principal,
        emit: Callable[[TraceEvent], None] = _noop,
    ) -> TurnResult:
        if not isinstance(principal, Principal):
            # Fail closed: a caller that still passes `emit` third has not
            # been given a role, and a turn never runs without one.
            raise TypeError("execute() needs the caller's Principal")
        turn_id = self._new_id()
        # The gate sees this conversation's token map and nothing else.
        t0 = self._monotonic()
        gate = TokenMapGate(conversation.token_map)
        view_options: dict[str, Any] = {}
        if self._time_budget_s is not None:
            # Hosted (C3 S2): the SAME cut-off the graph uses between steps also stops a router's
            # fallback route, so one step cannot make two slow calls past the turn's bound.
            view_options.update(
                start_calls_before=t0 + self._time_budget_s, clock=self._monotonic
            )
        if self._person_daily_call_cap is not None:
            # Hosted web (Q204): every call of this turn counts for the person who asked.
            view_options["person"] = PersonLimit(principal.user_id, self._person_daily_call_cap)
        router = self._router.with_gate(gate, **view_options)
        ctx = TurnContext(
            conversation=conversation,
            user_text=user_text,
            router=router,
            turn_id=turn_id,
            emit=emit,
            t0=t0,
        )
        state: AgentState = {
            "turn_id": turn_id,
            "principal": principal,
            "messages": [],
            "step": 0,
            "rejections": 0,
            "proposals": 0,
            "verdicts": [],
            "routes_used": [],
            "completions": [],
            "events": [],
            "call_hashes": [],
            "proposal_keys": {},
            "read_results": {},
            "pending_calls": (),
        }
        final = self._graph.run(state, ctx)
        outcome: TurnOutcome = final["outcome"]
        by = final.get("answered_by") or {}
        answered = outcome is TurnOutcome.ANSWERED and bool(by)
        return TurnResult(
            outcome,
            final["text"],
            turn_id,
            final["step"],
            answered_by=by.get("model") if answered else None,
            via_cloud=bool(answered and by.get("from_cloud")),
            spend_fraction=self._spend_fraction(router),
            daily_call_cap=(
                getattr(router, "daily_call_cap", None)
                if outcome is TurnOutcome.DAILY_CAP_REACHED
                else None
            ),
            daily_cap_scope=(
                getattr(router, "daily_cap_scope", None)
                if outcome is TurnOutcome.DAILY_CAP_REACHED
                else None
            ),
        )

    @staticmethod
    def _spend_fraction(router: Any) -> Decimal | None:
        # Read after the turn is recorded: the meter then already holds it.
        status = getattr(router, "recorded_spend_status", None)
        if status is None or not getattr(router, "has_meter", False):
            return None
        return status().fraction
