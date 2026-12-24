"""One Ask FinHive turn as a LangGraph StateGraph (lane F, issue #74).

The nodes and edges are the ones in `contract.py`. The graph, not the model,
owns every decision that matters: which tools are offered (turn mode and the
caller's role), how many steps run, when a repeated call stops the loop, when
a transient tool failure is retried, and which model answers.

LangGraph rules kept here (docs/SECURITY_AND_LEARNINGS.md):
  - a node returns a partial state update and never mutates the state;
  - every list key has an append reducer (see `AgentState`);
  - one edge out of each node per decision (conditional edges, never two
    plain edges from one node, which would run both in parallel);
  - no checkpointer: the state lives for one turn.

Per-turn objects that are not state (the conversation, the emit callback, the
router view bound to this conversation's masking gate) travel in
`config["configurable"]["ctx"]`, so the compiled graph is shared across turns.

Failure handling is fixed text by construction: no node puts `str(exc)` anywhere
a person or a log can read it, because those strings can carry names and amounts.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from finhive_app.application.agent.graph.contract import (
    AgentState,
    JudgeMode,
    ProposedStep,
    StepJudge,
    StepVerdict,
)
from finhive_app.application.agent.grounding import faithfulness_proxy, turn_context
from finhive_app.application.agent.llm_port import Completion, LLMError, ToolCall
from finhive_app.application.agent.llm_router import (
    STEP_UP_AFTER_STEPS,
    DailyCapReachedError,
    LLMRouter,
    MaskingViolation,
    SpendCapReachedError,
)
from finhive_app.application.agent.system_prompt import (
    PROMPT_VERSION,
    SYSTEM_MESSAGE,
    UNTRUSTED_CLOSE,
    UNTRUSTED_OPEN,
)
from finhive_app.application.agent.tokeniser import (
    PlaintextLeakError,
    TokenBudgetExceededError,
    UnknownTokenError,
    assert_no_plaintext,
)
from finhive_app.application.agent.tool_registry import (
    TOOL_SPECS,
    ToolArgsError,
    ToolMode,
    ToolRegistry,
    UnknownToolError,
    parse_args,
    tool_schemas,
)
from finhive_app.application.agent.tools.observations import ErrorCode, error
from finhive_app.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from finhive_app.application.agent.turn_mode import turn_mode
from finhive_app.application.interfaces.identity import (
    TOOL_MIN_ROLE,
    Principal,
    at_least,
)
from finhive_app.application.interfaces.turn_recorder import (
    ToolTiming,
    TurnRecord,
    TurnRecorder,
)

MAX_STEPS = 6
MAX_VALIDATION_RETRIES = 2
# [REVIEW REQUIRED] how many earlier answered turns the model is shown.
HISTORY_TURNS = 3
# KCH-246 (owner decision D2): longest typed question accepted, in characters.
MAX_PROMPT_CHARS = 2000
# The graph owns retries: a READ tool that reports a transient failure is run
# again this many times before the model is told the tool is unavailable.
MAX_TOOL_RETRIES = 1
# ASI02/LLM06: one drafted change per question. More is a new question.
MAX_PROPOSALS_PER_TURN = 1
# LLM06 (#85): READ tool calls the graph runs in one step. A fifth call in the
# same step is refused with `READ_LIMIT`; the model may ask again in a later
# step, which is still bounded by MAX_STEPS.
MAX_READ_CALLS_PER_STEP = 4

OUTCOME_TEXT: Mapping[TurnOutcome, str] = {
    TurnOutcome.BUDGET_EXHAUSTED: (
        f"I could not finish within {MAX_STEPS} steps. Please ask a narrower question."
    ),
    TurnOutcome.VALIDATION_EXHAUSTED: (
        "I could not form a valid request for that. Please rephrase the question."
    ),
    TurnOutcome.INCOMPLETE_ANSWER: (
        "The answer came back incomplete. Please ask again."
    ),
    TurnOutcome.BLOCKED_PLAINTEXT: (
        "I stopped before sending the next request: it or an answer contained "
        "data that must not leave this machine. Please rephrase and ask again."
    ),
    TurnOutcome.UNKNOWN_TOKEN: (
        "Codes such as B001 or AMOUNT_1 cannot be typed. Please rewrite the "
        "question without them."
    ),
    TurnOutcome.PROMPT_TOO_LONG: (
        f"That question is too long (limit {MAX_PROMPT_CHARS:,} characters). "
        "Please shorten it."
    ),
    TurnOutcome.CONVERSATION_FULL: (
        "This conversation has reached its limit. Please start a new one."
    ),
    TurnOutcome.LLM_ERROR: "The assistant is unavailable right now. Please try again.",
    TurnOutcome.INTERNAL_ERROR: "Something went wrong while answering. Please try again.",
    TurnOutcome.LOOP_DETECTED: (
        "I stopped because I was repeating the same step. Please ask in a different way."
    ),
    TurnOutcome.SPEND_CAP_REACHED: (
        "The monthly limit for the AI service is reached, so I cannot answer "
        "until next month. Nothing was sent."
    ),
    TurnOutcome.DAILY_CAP_REACHED: (
        "The daily limit for the AI service is reached. It resets at midnight IST. "
        "Nothing was sent."
    ),
}

# READ_LIMIT is deliberately not a rejection: the call was fine, the step was
# full, so refusing it must not spend the turn's validation retries.
_REJECTED_CODES = frozenset(
    {"INVALID_ARGS", "UNKNOWN_TOKEN", "CHANGE_NOT_REQUESTED", "FORBIDDEN", "PROPOSAL_LIMIT"}
)
# "transient": the same request may work if the model fixes it, or the tool
# comes back. Every other code is "terminal": stop calling this tool for this
# request and tell the person.
_TRANSIENT_CODES = frozenset(
    {
        "INVALID_ARGS",
        "UNKNOWN_TOKEN",
        "CONFIRM_REQUIRED",
        "UNRESOLVED_ENTITY",
        "TOOL_UNAVAILABLE",
        "READ_LIMIT",
    }
)


class TransientToolError(Exception):
    """A tool handler raises this when the failure may clear on a retry. The
    graph retries (MAX_TOOL_RETRIES); the model never decides to."""


class NoOpStepJudge:
    """The default judge: records nothing. Lane G supplies the Laya judge."""

    def judge(self, step: ProposedStep) -> StepVerdict:
        return StepVerdict(1.0, True, JudgeMode.SHADOW, "noop", 0.0)


# Every declared argument name across all tools: the only `loc` parts a
# validation error may name back to the model. An invented key could itself
# be a name, so anything else is replaced.
_KNOWN_FIELDS: frozenset[str] = frozenset(
    name for spec in TOOL_SPECS.values() for name in spec.args_model.model_fields
)
_AMOUNT_TOKEN_RE = re.compile(r"AMOUNT_[0-9]+")
_RULE_RE = re.compile(r"^[a-z0-9_.]{1,60}$")


def amount_arg_is_not_a_token(raw: str) -> bool:
    """True when any `amount` argument is present and is not an AMOUNT_n token
    string. The model is never shown a raw amount, so a number there was
    invented; it must not reach a handler (a PROPOSE tool would persist it).
    Whether the token was issued is `detokenise_args`'s check."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return False  # not JSON: parse_args reports it

    def walk(node: Any) -> bool:
        if isinstance(node, Mapping):
            for key, value in node.items():
                if key == "amount" and value is not None:
                    if not (isinstance(value, str) and _AMOUNT_TOKEN_RE.fullmatch(value)):
                        return True
                elif walk(value):
                    return True
        elif isinstance(node, list):
            return any(walk(v) for v in node)
        return False

    return walk(data)


def scrub_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for item in exc.errors(include_input=False, include_url=False, include_context=False):
        loc = ".".join(
            str(p) if isinstance(p, int) or p in _KNOWN_FIELDS else "?" for p in item["loc"]
        )
        rule = item["type"] if _RULE_RE.match(item["type"]) else "invalid"
        parts.append(f"argument '{loc}' failed rule '{rule}'")
    return "; ".join(parts) or "arguments failed validation"


def tool_message(call_id: str, observation: Mapping[str, Any]) -> dict[str, Any]:
    # A JSON payload can only hold "<" inside a string, where < is the
    # same character: escaping it means data can never spell UNTRUSTED_CLOSE.
    body = json.dumps(observation, ensure_ascii=False).replace("<", "\\u003c")
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": f"{UNTRUSTED_OPEN}\n{body}\n{UNTRUSTED_CLOSE}",
    }


def assistant_message(completion: Completion) -> dict[str, Any]:
    """The model's own message exactly as it came back (KCH-238 review 2 n2:
    the tokeniser skips its Q/N-text check for the assistant role, so what is
    stored under that role must be the raw completion, never rehydrated)."""
    message: dict[str, Any] = {"role": "assistant", "content": completion.content}
    if completion.tool_calls:
        message["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in completion.tool_calls
        ]
    return message


def call_hash(name: str, raw_arguments: str) -> str:
    """Loop-detection and idempotency key: the tool and its arguments, with the
    JSON normalised so key order and spacing do not hide a repeat. Built from
    the tokenised arguments the model sent, so it holds no name or amount."""
    try:
        canonical = json.dumps(json.loads(raw_arguments), sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        canonical = raw_arguments or ""
    return hashlib.sha256(f"{name}\x00{canonical}".encode()).hexdigest()


def args_hash(name: str, args: Any) -> str:
    """Hash of the VALIDATED arguments (defaults applied, sorted keys), so the
    same call cannot be dressed up as a different one with an explicit null or
    a reordered key. Real values go in; only the digest comes out."""
    canonical = json.dumps(args.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{name}\x00{canonical}".encode()).hexdigest()


class _LoopDetected(Exception):
    """Internal: the turn is repeating itself. Never escapes `act`."""


@dataclass
class _Scratch:
    """One `act` call's working copy of the turn's repeat bookkeeping."""

    prior: Counter[str]
    prior_keys: frozenset[str]
    keys: dict[str, Any]
    reads: dict[str, Any]
    proposals: int
    read_calls: int = 0  # READ calls seen in this step, run or not
    hashes: list[str] = field(default_factory=list)
    new_keys: dict[str, Any] = field(default_factory=dict)
    new_reads: dict[str, Any] = field(default_factory=dict)

    def seen(self, digest: str) -> int:
        return self.prior[digest] + self.hashes.count(digest)


_WORDED_AMOUNT_RE = re.compile(
    r"\b(?:lakhs?|lacs?|crores?|thousands?|millions?|billions?)\b", re.IGNORECASE
)


def _history_tool_results(conversation: Any) -> list[dict[str, Any]]:
    """Tool results (tokenised) of the earlier turns the model is shown."""
    out: list[dict[str, Any]] = []
    for past in conversation.turns[-HISTORY_TURNS:]:
        for message in past:
            if message.get("role") != "tool":
                continue
            body = str(message.get("content", ""))
            body = body.removeprefix(UNTRUSTED_OPEN).removesuffix(UNTRUSTED_CLOSE).strip()
            try:
                parsed = json.loads(body)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                out.append(parsed)
    return out


def _unsupported_worded_amount(answer: str, context: list[Any]) -> bool:
    words = {m.group(0).lower() for m in _WORDED_AMOUNT_RE.finditer(answer)}
    if not words:
        return False
    source = json.dumps(context, ensure_ascii=False, default=str).lower()
    return any(word not in source for word in words)


def _noop_emit(event: TraceEvent) -> None:
    return None


@dataclass
class TurnContext:
    """Per-turn, non-state objects. Held in `config["configurable"]["ctx"]`."""

    conversation: Any  # use_cases.agent.run_agent_turn.Conversation
    user_text: str
    router: LLMRouter
    turn_id: str = ""
    question_tokenised: str | None = None  # set at ingress
    emit: Callable[[TraceEvent], None] = _noop_emit
    mode: ToolMode = ToolMode.READ
    tools: list[dict[str, Any]] = field(default_factory=list)
    propose_registry: ToolRegistry | None = None
    t0: float = 0.0
    # Per-turn bookkeeping for the record (not graph state): one `fell_back` per
    # model call, one timing per tool handler that ran.
    fell_back: list[bool] = field(default_factory=list)
    tool_timings: list[ToolTiming] = field(default_factory=list)


def _ctx(config: RunnableConfig) -> TurnContext:
    return config["configurable"]["ctx"]


def _fail(outcome: TurnOutcome) -> dict[str, Any]:
    return {"outcome": outcome}


def _safe(node: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Map what a node may raise to a fixed outcome. The order matters:
    TokenBudgetExceededError IS a PlaintextLeakError."""

    def run(self: AgentTurnGraph, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        try:
            return node(self, state, config)
        except TokenBudgetExceededError:
            _ctx(config).conversation.closed = True
            return _fail(TurnOutcome.CONVERSATION_FULL)
        except (PlaintextLeakError, MaskingViolation):
            return _fail(TurnOutcome.BLOCKED_PLAINTEXT)
        except UnknownTokenError:
            return _fail(TurnOutcome.UNKNOWN_TOKEN)
        except DailyCapReachedError:  # before its parent: a daily refusal is its own outcome
            return _fail(TurnOutcome.DAILY_CAP_REACHED)
        except SpendCapReachedError:
            return _fail(TurnOutcome.SPEND_CAP_REACHED)
        except LLMError:
            return _fail(TurnOutcome.LLM_ERROR)
        except Exception:
            # A handler bug. Fixed text only: str(exc) can carry names.
            return _fail(TurnOutcome.INTERNAL_ERROR)

    run.__name__ = node.__name__
    return run


def _to_finish_on_outcome(otherwise: str) -> Callable[[AgentState], str]:
    def route(state: AgentState) -> str:
        return "finish" if state.get("outcome") is not None else otherwise

    return route


def _after_choose(state: AgentState) -> str:
    if state.get("outcome") is not None:
        return "finish"
    return "judge_step" if state.get("pending_calls") else "answer"


class AgentTurnGraph:
    def __init__(
        self,
        read_registry: ToolRegistry,
        propose_registry_for: Callable[..., ToolRegistry],
        *,
        judge: StepJudge | None = None,
        recorder: TurnRecorder,
        monotonic: Callable[[], float] = time.monotonic,
        time_budget_s: float | None = None,
    ) -> None:
        self._read_registry = read_registry
        self._propose_registry_for = propose_registry_for
        self._judge: StepJudge = judge or NoOpStepJudge()
        self._recorder = recorder
        self._monotonic = monotonic
        # Hosted mode (C2 review S2): no new model call starts once the turn has run this long,
        # so a turn ends by itself before the request's time limit. None: no limit.
        self._time_budget_s = time_budget_s
        # Schemas per offered-mode set. Which set a turn gets is decided in
        # guard_input from the typed text AND the caller's role.
        self._read_only_tools = tool_schemas(frozenset({ToolMode.READ}))
        self._all_tools = tool_schemas()
        self.graph = self._build()

    # ── wiring ───────────────────────────────────────────────────────────

    def _build(self) -> Any:
        builder = StateGraph(AgentState)
        for name, fn in (
            ("guard_input", self.guard_input),
            ("choose", self.choose),
            ("judge_step", self.judge_step),
            ("act", self.act),
            ("answer", self.answer),
            ("ground", self.ground),
        ):
            builder.add_node(name, fn)
        builder.add_node("finish", self.finish)
        builder.add_edge(START, "guard_input")
        builder.add_conditional_edges(
            "guard_input", _to_finish_on_outcome("choose"), ["choose", "finish"]
        )
        builder.add_conditional_edges(
            "choose", _after_choose, ["judge_step", "answer", "finish"]
        )
        builder.add_edge("judge_step", "act")
        builder.add_conditional_edges("act", _to_finish_on_outcome("choose"), ["choose", "finish"])
        builder.add_conditional_edges(
            "answer", _to_finish_on_outcome("ground"), ["ground", "finish"]
        )
        builder.add_edge("ground", "finish")
        builder.add_edge("finish", END)
        return builder.compile()

    def run(self, state: AgentState, ctx: TurnContext) -> AgentState:
        return self.graph.invoke(
            state, config={"recursion_limit": 60, "configurable": {"ctx": ctx}}
        )

    def _emit(self, ctx: TurnContext, event: TraceEvent) -> TraceEvent:
        ctx.emit(event)
        return event

    # ── nodes ────────────────────────────────────────────────────────────

    @_safe
    def guard_input(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        ctx = _ctx(config)
        conversation = ctx.conversation
        if conversation.closed:
            return _fail(TurnOutcome.CONVERSATION_FULL)
        if len(ctx.user_text) > MAX_PROMPT_CHARS:
            return _fail(TurnOutcome.PROMPT_TOO_LONG)
        # Latched once from the user's typed text only (KCH-246 D1). PROPOSE
        # tools are offered only when the text asks for a change AND the
        # caller's role may propose (TOOL_MIN_ROLE). Structural, not a prompt.
        ctx.mode = turn_mode(ctx.user_text)
        principal: Principal = state["principal"]
        may_propose = at_least(principal.role, TOOL_MIN_ROLE[ToolMode.PROPOSE.value])
        offer_propose = ctx.mode is ToolMode.PROPOSE and may_propose
        ctx.tools = self._all_tools if offer_propose else self._read_only_tools
        # Ingress: a typed token-shaped literal raises UnknownTokenError here,
        # before any model call.
        question = conversation.token_map.tokenise_prompt(ctx.user_text)
        ctx.question_tokenised = question
        # The router's spend reservations are filed under the id this turn is
        # recorded under, so the ledger and the recorded turn are one entry.
        bind = getattr(ctx.router, "bind_turn", None)
        if bind is not None and ctx.turn_id:
            bind(ctx.turn_id)
        return {
            "question_tokenised": question,
            "messages": [{"role": "user", "content": question}],
        }

    @_safe
    def choose(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        ctx = _ctx(config)
        if (
            self._time_budget_s is not None
            and self._monotonic() - ctx.t0 >= self._time_budget_s
        ):
            return _fail(TurnOutcome.BUDGET_EXHAUSTED)
        conversation = ctx.conversation
        step = state["step"] + 1
        history = [m for past in conversation.turns[-HISTORY_TURNS:] for m in past]
        messages = [dict(SYSTEM_MESSAGE), *history, *state["messages"]]
        # Step up after a failed argument validation, or once the turn is long.
        step_up = state["rejections"] > 0 or step > STEP_UP_AFTER_STEPS
        routed = ctx.router.complete(messages, ctx.tools, step_up=step_up)
        completion = routed.completion
        ctx.fell_back.append(bool(routed.fell_back))
        update: dict[str, Any] = {
            "step": step,
            "completions": [completion],
            "routes_used": [routed.route],
            "messages": [assistant_message(completion)],
            "pending_calls": tuple(completion.tool_calls),
            "answered_by": {
                "model": completion.model,
                "route": routed.route,
                "from_cloud": routed.from_cloud,
                "fell_back": routed.fell_back,
                "fallback_reason": routed.fallback_reason,
            },
        }
        if completion.tool_calls and completion.content and completion.content.strip():
            update["events"] = [
                self._emit(
                    ctx,
                    TraceEvent(TraceKind.THOUGHT, step, MAX_STEPS, text=completion.content),
                )
            ]
        return update

    def judge_step(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        """Shadow mode: the verdict is recorded and never changes the turn. A
        judge error is swallowed: a judge failure must never block a turn."""
        if isinstance(self._judge, NoOpStepJudge):
            return {}
        prior = tuple(
            m["content"] for m in state["messages"] if m.get("role") == "tool"
        )
        verdicts: list[StepVerdict] = []
        for call in state.get("pending_calls", ()):
            spec = TOOL_SPECS.get(call.name)
            step = ProposedStep(
                turn_id=state["turn_id"],
                step=state["step"],
                tool=call.name,
                tool_mode=spec.mode.value if spec else "read",
                arguments_tokenised=call.arguments,
                question_tokenised=state.get("question_tokenised", ""),
                prior_observations_tokenised=prior,
            )
            try:
                verdicts.append(self._judge.judge(step))
            except Exception:  # noqa: BLE001, S112 - shadow judge: never block the turn
                continue
        return {"verdicts": verdicts} if verdicts else {}

    @_safe
    def act(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        ctx = _ctx(config)
        tm = ctx.conversation.token_map
        step = state["step"]
        principal: Principal = state["principal"]
        scratch = _Scratch(
            prior=Counter(state.get("call_hashes", ())),
            prior_keys=frozenset(state.get("proposal_keys", {})),
            keys=dict(state.get("proposal_keys", {})),
            reads=dict(state.get("read_results", {})),
            proposals=state["proposals"],
        )
        messages: list[dict[str, Any]] = []
        events: list[TraceEvent] = []
        rejections = state["rejections"]
        proposals = state["proposals"]
        outcome: TurnOutcome | None = None

        def update() -> dict[str, Any]:
            result: dict[str, Any] = {
                "messages": messages,
                "events": events,
                "call_hashes": scratch.hashes,
                "proposal_keys": scratch.new_keys,
                "read_results": scratch.new_reads,
                "rejections": rejections,
                "proposals": proposals,
            }
            if outcome is not None:
                result["outcome"] = outcome
            return result

        for call in state.get("pending_calls", ()):
            events.append(
                self._emit(
                    ctx,
                    TraceEvent(
                        TraceKind.ACTION, step, MAX_STEPS, text=call.arguments, tool=call.name
                    ),
                )
            )
            try:
                observation, is_proposal = self._dispatch(ctx, principal, tm, call, scratch)
            except _LoopDetected:
                outcome = TurnOutcome.LOOP_DETECTED
                return update()
            tokenised = tm.tokenise_observation(observation)
            messages.append(tool_message(call.id, tokenised))
            events.append(
                self._emit(
                    ctx,
                    TraceEvent(
                        TraceKind.PROPOSAL if is_proposal else TraceKind.OBSERVATION,
                        step,
                        MAX_STEPS,
                        tool=call.name,
                        payload=tokenised,
                    ),
                )
            )
            code = (observation.get("error") or {}).get("code")
            if is_proposal:
                proposals += 1
            if code in _REJECTED_CODES:
                rejections += 1
                if rejections > MAX_VALIDATION_RETRIES:
                    outcome = TurnOutcome.VALIDATION_EXHAUSTED
                    return update()
        if step >= MAX_STEPS:
            outcome = TurnOutcome.BUDGET_EXHAUSTED
        return update()

    @_safe
    def answer(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        ctx = _ctx(config)
        completion: Completion = state["completions"][-1]
        text = completion.content
        if completion.finish_reason == "length" or text is None or not text.strip():
            return _fail(TurnOutcome.INCOMPLETE_ANSWER)
        # The answer is about to be stored as history and shown: a name or a
        # raw amount in it is stopped here, not one step later.
        assert_no_plaintext(
            {"messages": [assistant_message(completion)]}, ctx.conversation.token_map
        )
        return {"answer_tokenised": text}

    @_safe
    def ground(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        """Faithfulness: every checkable fact in the answer (code, reference id,
        date, count, rate) must appear in this turn's tool results, in the tool
        results of the history the model was shown, or in the question. An
        unsupported fact ends the turn as INCOMPLETE_ANSWER. An amount written
        in words (lakh, crore, thousand) is held to the same rule: tool results
        carry amounts as AMOUNT_n tokens, so a worded amount has no source."""
        ctx = _ctx(config)
        context: list[Any] = [
            *turn_context(state.get("events", ())),
            *_history_tool_results(ctx.conversation),
            state["question_tokenised"],
        ]
        answer = state["answer_tokenised"] or ""
        result = faithfulness_proxy(answer, context)
        if result.unsupported or _unsupported_worded_amount(answer, context):
            return _fail(TurnOutcome.INCOMPLETE_ANSWER)
        return {}

    def finish(self, state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        ctx = _ctx(config)
        conversation = ctx.conversation
        outcome = state.get("outcome") or TurnOutcome.ANSWERED
        text = ""
        if outcome is TurnOutcome.ANSWERED:
            try:
                text = conversation.token_map.rehydrate(state["answer_tokenised"] or "")
                conversation.turns.append(list(state["messages"]))
            except Exception:  # noqa: BLE001 - fixed text only
                outcome = TurnOutcome.INTERNAL_ERROR
        if outcome is not TurnOutcome.ANSWERED:
            text = OUTCOME_TEXT[outcome]
            if state["proposals"]:
                # A proposal is persisted the moment its tool returns; a turn
                # that then fails must not leave the user thinking nothing
                # happened.
                text += (
                    f" {state['proposals']} draft proposal(s) from this question were "
                    "queued for approval; review them in Pending Approval."
                )
        final = TraceEvent(
            kind=TraceKind.FINAL,
            step=state["step"],
            max_steps=MAX_STEPS,
            text=text,
            outcome=outcome,
            payload=self._label(state),
        )
        self._emit(ctx, final)
        events = [*state.get("events", ()), final]
        self._recorder.record(
            TurnRecord(
                conversation_id=conversation.conversation_id,
                turn_id=state["turn_id"],
                prompt_version=PROMPT_VERSION,
                # R1: an oversized prompt is never stored.
                user_text="" if outcome is TurnOutcome.PROMPT_TOO_LONG else ctx.user_text,
                outcome=outcome,
                step_count=state["step"],
                events=tuple(events),
                completions=tuple(state.get("completions", ())),
                latency_ms=int((self._monotonic() - ctx.t0) * 1000),
                fell_back=tuple(ctx.fell_back),
                tool_timings=tuple(ctx.tool_timings),
                asked_by=getattr(state.get("principal"), "user_id", None),
            )
        )
        end_turn = getattr(ctx.router, "end_turn", None)
        if end_turn is not None:
            with contextlib.suppress(Exception):  # a ledger tidy-up never fails the answer
                end_turn()
        return {"text": text, "outcome": outcome, "events": [final]}

    @staticmethod
    def _label(state: AgentState) -> dict[str, Any] | None:
        """Which model answered, for the trace and the tab (ARB D-18 item 4).
        Model and route names only: nothing here is NPI."""
        by = state.get("answered_by")
        if by is None:
            return None
        return dict(by)

    # ── tool dispatch ────────────────────────────────────────────────────

    def _dispatch(
        self,
        ctx: TurnContext,
        principal: Principal,
        tm: Any,
        call: ToolCall,
        scratch: _Scratch,
    ) -> tuple[dict[str, Any], bool]:
        """(observation, is_proposal). Every model-side mistake becomes an
        observation the model can read; nothing about the offending value is
        echoed back.

        Repeats are judged on the VALIDATED arguments (defaults applied, key
        order and explicit nulls ignored), never on the raw JSON:
          - a repeated READ call replays the stored result once, and a third
            identical call is a loop;
          - one PROPOSE call per turn. The same call again in the same step
            replays; in a later step it is a loop; a different one is refused.
        A call that never validated is judged on its raw text: repeating it is
        a loop."""
        name, raw_arguments = call.name, call.arguments
        raw = "r:" + call_hash(name, raw_arguments)

        def refuse(observation: dict[str, Any]) -> tuple[dict[str, Any], bool]:
            if scratch.prior[raw]:
                raise _LoopDetected
            scratch.hashes.append(raw)
            return self._annotate(observation), False

        try:
            mode = self._read_registry.mode(name)
            # Defence in depth: the model was only offered tools its role may
            # use, and the role is checked again here before anything runs.
            if not at_least(principal.role, TOOL_MIN_ROLE[mode.value]):
                return refuse(
                    error(
                        ErrorCode.FORBIDDEN,
                        "this tool is not available to the signed-in role",
                        "answer from reads; tell the user a change needs a higher role",
                    )
                )
            if mode is ToolMode.READ:
                scratch.read_calls += 1
                if scratch.read_calls > MAX_READ_CALLS_PER_STEP:
                    # Not hashed and not a rejection: the same call may be asked
                    # again in a later step and then runs.
                    return self._annotate(
                        error(
                            ErrorCode.READ_LIMIT,
                            f"only {MAX_READ_CALLS_PER_STEP} read calls run in one step; "
                            "this one was not run",
                            "ask for the rest in your next step, or answer from what you have",
                        )
                    ), False
            if mode is ToolMode.PROPOSE and ctx.mode is not ToolMode.PROPOSE:
                return refuse(
                    error(
                        ErrorCode.CHANGE_NOT_REQUESTED,
                        "the user did not ask for a change in this question",
                        "answer from reads; tell the user to ask for the change explicitly",
                    )
                )
            if amount_arg_is_not_a_token(raw_arguments):
                return refuse(
                    error(
                        ErrorCode.INVALID_ARGS,
                        "argument 'amount' must be an AMOUNT_n token from this conversation",
                        "pass the AMOUNT_n token you were shown, as a string; never a number",
                    )
                )
            args = parse_args(name, tm.detokenise_args(raw_arguments))
        except UnknownTokenError:
            return refuse(
                error(
                    ErrorCode.UNKNOWN_TOKEN,
                    "an argument contains a token that was never issued in this conversation",
                    "use only tokens you were shown, exactly as written, then retry",
                )
            )
        except ValidationError as exc:
            return refuse(
                error(
                    ErrorCode.INVALID_ARGS,
                    scrub_validation_error(exc),
                    "fix the named arguments and call the tool again",
                )
            )
        except (ToolArgsError, UnknownToolError):
            return refuse(
                error(
                    ErrorCode.INVALID_ARGS,
                    "the tool call was not valid: unknown tool, or arguments that "
                    "are not a JSON object",
                    "call one of the listed tools with valid JSON arguments",
                )
            )

        digest = "v:" + args_hash(name, args)
        if mode is ToolMode.READ:
            if digest in scratch.reads:
                if scratch.seen(digest) >= 2:
                    raise _LoopDetected
                scratch.hashes.append(digest)
                return {**scratch.reads[digest], "replayed": True}, False
            if scratch.prior[digest]:
                raise _LoopDetected  # the same failing call again
            observation = self._timed(
                ctx, name, self._read_registry.handler(name), args, retry=True
            )
            scratch.hashes.append(digest)
            if observation.get("ok") is True:
                scratch.reads[digest] = observation
                scratch.new_reads[digest] = observation
            return self._annotate(observation), False

        if digest in scratch.keys:
            if digest in scratch.prior_keys:
                raise _LoopDetected
            scratch.hashes.append(digest)
            return {**scratch.keys[digest], "replayed": True}, False
        if scratch.prior[digest]:
            raise _LoopDetected  # the same failing call again
        if scratch.proposals >= MAX_PROPOSALS_PER_TURN:
            scratch.hashes.append(digest)
            return self._annotate(
                error(
                    ErrorCode.PROPOSAL_LIMIT,
                    "only one change can be drafted per question; one is already queued",
                    "tell the user to ask for the next change in a new question",
                )
            ), False
        if ctx.propose_registry is None:
            ctx.propose_registry = self._propose_registry_for(
                user_request=ctx.user_text,
                turn_id=ctx.turn_id,
                question_tokenised=ctx.question_tokenised,
            )
        observation = self._timed(
            ctx, name, ctx.propose_registry.handler(name), args, retry=False
        )
        scratch.hashes.append(digest)
        is_proposal = observation.get("ok") is True
        if is_proposal:
            scratch.proposals += 1
            scratch.keys[digest] = observation
            scratch.new_keys[digest] = observation
        return self._annotate(observation), is_proposal

    def _timed(
        self,
        ctx: TurnContext,
        name: str,
        handler: Callable[[Any], dict[str, Any]],
        args: Any,
        *,
        retry: bool,
    ) -> dict[str, Any]:
        """Run a handler and note how long it took (retries included)."""
        started = self._monotonic()
        try:
            return self._run_handler(handler, args, retry=retry)
        finally:
            ctx.tool_timings.append(ToolTiming(name, (self._monotonic() - started) * 1000))

    @staticmethod
    def _run_handler(
        handler: Callable[[Any], dict[str, Any]], args: Any, *, retry: bool
    ) -> dict[str, Any]:
        attempts = 1 + (MAX_TOOL_RETRIES if retry else 0)
        for attempt in range(attempts):
            try:
                return handler(args)
            except TransientToolError:
                if attempt + 1 < attempts:
                    continue
        return error(
            ErrorCode.TOOL_UNAVAILABLE,
            "the tool could not complete right now",
            "do not call it again; tell the user it is unavailable and answer without it",
        )

    @staticmethod
    def _annotate(observation: dict[str, Any]) -> dict[str, Any]:
        """Every error says whether to retry (transient) or stop (terminal)."""
        err = observation.get("error")
        if observation.get("ok") is False and isinstance(err, dict) and "failure" not in err:
            code = err.get("code")
            kind = "transient" if code in _TRANSIENT_CODES else "terminal"
            return {**observation, "error": {**err, "failure": kind}}
        return observation
