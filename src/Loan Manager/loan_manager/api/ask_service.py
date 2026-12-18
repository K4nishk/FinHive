"""Ask FinHive behind the API (lane ASK-WEB; Q197): one question in, one answer out.

The desktop agent is `RunAgentTurn` (application/agent/graph): a bounded turn of at most six
model calls, with the masking gate in front of every call, the role check in front of every tool
and the daily and monthly caps counted before every call. This module builds the SAME turn for
the web and hands it a question and the signed-in `Principal`. It adds nothing to what the agent
may do:

- a viewer is offered READ tools only (`TOOL_MIN_ROLE`), so a viewer gets answers and no proposal;
- a change is a PROPOSAL: the PROPOSE tools write a PENDING report (actor AGENT) and nothing in
  the loan book moves until the owner approves it (the same approval the desktop's Pending
  Approval tab uses, here `POST /api/agent/turns/{id}/confirm`);
- the web has no conversation: every question opens a fresh one (a new token map over the
  current book), so the service holds no state of a person's between requests.

The model key comes from the ENVIRONMENT only (`OPENROUTER_API_KEY`, or the variable
`api_key_env` names); it is read by the client when the router is built and is never put in a
log line, a body or an error. With no key, or with the hosted switch off (`FINHIVE_ASK_ENABLED`),
the service raises `AskNotSetUp` and the route answers a plain 503. Nothing here logs a question,
an answer, a name or an amount.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from loan_manager import config
from loan_manager.application.agent.llm_port import LLMConfigError
from loan_manager.application.agent.llm_router import ist_day_window_utc
from loan_manager.application.agent.trace import TurnOutcome
from loan_manager.application.dtos.report_dto import ReportDTO
from loan_manager.application.interfaces.identity import Principal, Role, at_least
from loan_manager.application.use_cases.agent.run_agent_turn import (
    OUTCOME_TEXT,
    RunAgentTurn,
    TurnResult,
)
from loan_manager.application.use_cases.reports.get_reports import GetPendingReports
from loan_manager.domain.value_objects.status import ReportActor

# Who may confirm a drafted change: the same role the approval queue asks for (Q19, ARD section 8
# `reports_approve_owner_only`). Proposing is one rung lower (`TOOL_MIN_ROLE`: a bookkeeper), so a
# bookkeeper's proposal waits in the queue for the owner, as a form report does.
CONFIRM_MIN_ROLE = Role.OWNER

# What the person sees when a turn ended without an answer and `OUTCOME_TEXT` has no sentence.
GENERIC_FAILURE_TEXT = "Something went wrong with that question. Please try again."


class AskNotSetUp(Exception):
    """Ask FinHive cannot run here: switched off, or no model key. Carries no text on purpose."""


@dataclass(frozen=True)
class AskResult:
    turn: TurnResult
    text: str  # the answer, or the fixed sentence of a turn that did not answer
    proposal: ReportDTO | None
    can_confirm: bool


def text_for(turn: TurnResult) -> str:
    """The model's answer for an answered turn; a FIXED sentence for anything else. An
    unanswered turn's own text is never shown (it can hold a name or an amount)."""
    if turn.outcome is TurnOutcome.ANSWERED:
        return turn.text
    return OUTCOME_TEXT.get(turn.outcome, GENERIC_FAILURE_TEXT)


def seconds_until_the_daily_cap_resets(now: datetime | None = None) -> int:
    """Whole seconds to the next IST midnight, when the daily call cap (Q21) starts again."""
    moment = now or datetime.now(timezone.utc)
    end = ist_day_window_utc(moment)[1].replace(tzinfo=timezone.utc)
    return max(1, int((end - moment).total_seconds()))


def _router_settings() -> tuple[Any, Any]:
    """The router and base settings: `data/settings.json` when it has an `llm` block (a PC), else
    the documented defaults (the hosted service has no such file). `FINHIVE_ASK_DAILY_CALL_CAP`
    replaces the daily cap in both."""
    from loan_manager.infrastructure.llm.settings import (
        DEFAULT_KEY_ENV,
        OPENROUTER_URL,
        PRIMARY_MODEL,
        LLMSettings,
        RouterSettings,
        default_routes,
        load_llm_settings,
        load_router_settings,
    )

    try:
        router, base = load_router_settings(), load_llm_settings()
    except LLMConfigError:
        router = RouterSettings(routes=default_routes())
        base = LLMSettings(
            base_url=OPENROUTER_URL,
            model=PRIMARY_MODEL,
            api_key_env=DEFAULT_KEY_ENV,
            max_steps=6,
            timeout_s=60,
        )
    cap = config.ask_daily_call_cap()
    if cap is not None:
        router = router.model_copy(update={"daily_call_cap": cap})
    return router, base


class AskService:
    """Builds the turn once and runs one question at a time through it.

    `llm` is injectable: tests pass a fake router, so no test makes a live model call."""

    def __init__(self, container: Any, *, llm: Any = None) -> None:
        self._container = container
        self._llm = llm
        self._run_turn: RunAgentTurn | None = None
        self._lock = threading.Lock()

    def _build_router(self) -> Any:
        from loan_manager.infrastructure.llm.router_factory import build_router

        router, base = _router_settings()
        container = self._container
        return build_router(
            router,
            base,
            # The count lives in the ledger on a server database (T5), so a restart does not
            # reset the daily cap; every call is counted BEFORE it is made (the router reserves).
            container.get_spend_meter(),
            on_cap_hit=lambda name: container.metrics_store().record_cap_hit(name),
        )

    def _turn_runner(self) -> RunAgentTurn:
        with self._lock:
            if self._run_turn is None:
                try:
                    llm = self._llm if self._llm is not None else self._build_router()
                except LLMConfigError:
                    raise AskNotSetUp from None  # no key: a fixed answer, never the message
                self._run_turn = self._container.get_run_agent_turn(llm=llm)
            return self._run_turn

    def ask(self, question: str, principal: Principal) -> AskResult:
        if not config.ask_enabled():
            raise AskNotSetUp
        run_turn = self._turn_runner()
        conversation = self._container.get_start_agent_conversation().execute()
        turn = run_turn.execute(conversation, question, principal)
        proposal = self.proposal_of(turn.turn_id)
        return AskResult(
            turn=turn,
            text=text_for(turn),
            proposal=proposal,
            can_confirm=proposal is not None and at_least(principal.role, CONFIRM_MIN_ROLE),
        )

    def proposal_of(self, turn_id: str) -> ReportDTO | None:
        """The PENDING report this turn drafted (one change per question), or None."""
        pending = GetPendingReports(self._container.get_uow).execute()
        return next((r for r in pending if r.turn_id == turn_id), None)


def report_id_of_turn(container: Any, turn_id: str, asked_by: str) -> str | None:
    """The id of the report a turn drafted, whatever its status, but only when `asked_by` asked
    the turn. None for another person's turn, a turn that drafted nothing and a turn that does
    not exist: the caller cannot tell them apart, so a turn id cannot be probed."""
    from loan_manager.infrastructure.database.models import AgentTurnModel, ReportModel

    with container.get_uow() as uow:
        asker = (
            uow.session.query(AgentTurnModel.asked_by).filter(AgentTurnModel.id == turn_id).scalar()
        )
        if not asker or asker != asked_by:
            return None
        return (
            uow.session.query(ReportModel.report_id)
            .filter(ReportModel.turn_id == turn_id, ReportModel.actor == ReportActor.AGENT.value)
            .scalar()
        )

