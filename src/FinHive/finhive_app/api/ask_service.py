"""Ask FinHive behind the API (lane ASK-WEB; Q197): one question in, one answer out.

The desktop agent is `RunAgentTurn` (application/agent/graph): a bounded turn of at most six
model calls, with the masking gate in front of every call, the role check in front of every tool
and the daily and monthly caps counted before every call. This module builds the SAME turn for
the web and hands it a question and the signed-in `Principal`. It adds nothing to what the agent
may do:

- a viewer is offered READ tools only (`TOOL_MIN_ROLE`), so a viewer gets answers and no proposal;
- a change is a PROPOSAL: the PROPOSE tools write a PENDING report (actor AGENT) and nothing in
  the ledger moves until a role that could make that change by hand confirms it (the same
  approval the desktop's Pending Approval tab uses, here `POST /api/agent/turns/{id}/confirm`);
- the web has no conversation: every question opens a fresh one (a new token map over the
  current book), so the service holds no state of a person's between requests.

The model key is the one saved on the Account page (Q247), else the ENVIRONMENT's
(`OPENROUTER_API_KEY`, or the variable `api_key_env` names); a hosted service has the environment
only. A changed or removed key takes effect at the next question. It is never put in a log line, a
body or an error. With no key, or with the hosted switch off (`FINHIVE_ASK_ENABLED`),
the service raises `AskNotSetUp` and the route answers a plain 503. Nothing here logs a question,
an answer, a name or an amount.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from finhive_app import config
from finhive_app.application.agent.llm_port import LLMConfigError
from finhive_app.application.agent.llm_router import ist_day_window_utc
from finhive_app.application.agent.trace import TurnOutcome
from finhive_app.application.dtos.report_dto import ReportDTO
from finhive_app.application.errors import SecurityMovedError
from finhive_app.application.interfaces.identity import Principal
from finhive_app.application.use_cases.agent.run_agent_turn import (
    OUTCOME_TEXT,
    RunAgentTurn,
    TurnResult,
)
from finhive_app.application.use_cases.reports.get_reports import GetPendingReports
from finhive_app.domain.value_objects.status import CalculationMode, ReportActor

# Who may confirm a drafted change is `confirm_policy` (Q197a): the role the normal route for that
# kind of change asks for, read from the route itself.

# What the person sees when a turn ended without an answer and `OUTCOME_TEXT` has no sentence.
GENERIC_FAILURE_TEXT = "Something went wrong with that question. Please try again."


class AskNotSetUp(Exception):
    """Ask FinHive cannot run here: switched off, or no model key. Carries no text on purpose."""


@dataclass(frozen=True)
class AskResult:
    turn: TurnResult
    text: str  # the answer, or the fixed sentence of a turn that did not answer
    proposal: ReportDTO | None


# Added to the fixed sentence of a turn that stopped after it had drafted a change (C3 N1): the
# card is shown with it, so the draft is never left waiting where the person cannot see it.
PERSON_LIMIT_TEXT = (
    "You have used your calls for today. They come back at midnight IST. Nothing was sent."
)
DRAFT_KEPT_TEXT = (
    "A change drafted from this question is shown below. Nothing has changed until you confirm it."
)


def text_for(turn: TurnResult, has_proposal: bool = False) -> str:
    """The model's answer for an answered turn; a FIXED sentence for anything else. An
    unanswered turn's own text is never shown (it can hold a name or an amount)."""
    if turn.outcome is TurnOutcome.ANSWERED:
        return turn.text
    fixed = OUTCOME_TEXT.get(turn.outcome, GENERIC_FAILURE_TEXT)
    if turn.outcome is TurnOutcome.DAILY_CAP_REACHED and turn.daily_cap_scope == "person":
        fixed = PERSON_LIMIT_TEXT
    return f"{fixed} {DRAFT_KEPT_TEXT}" if has_proposal else fixed


def seconds_until_the_daily_cap_resets(now: datetime | None = None) -> int:
    """Whole seconds to the next IST midnight, when the daily call cap (Q21) starts again."""
    moment = now or datetime.now(timezone.utc)
    end = ist_day_window_utc(moment)[1].replace(tzinfo=timezone.utc)
    return max(1, int((end - moment).total_seconds()))


def _router_settings() -> tuple[Any, Any]:
    """The router and base settings: `data/settings.json` when it has an `llm` block (a PC), else
    the documented defaults (the hosted service has no such file). `FINHIVE_ASK_DAILY_CALL_CAP`
    replaces the daily cap in both."""
    from finhive_app.infrastructure.llm.settings import (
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
        self._key: str | None = None  # the key `_run_turn`'s model clients were built with
        self._lock = threading.Lock()

    def _build_router(self) -> Any:
        from finhive_app.infrastructure.llm.router_factory import build_router

        router, base = _router_settings()
        container = self._container
        return build_router(
            router,
            base,
            # The count lives in the ledger on a server database (T5), so a restart does not
            # reset the daily cap; every call is counted BEFORE it is made (the router reserves).
            container.get_spend_meter(),
            client_factory=container._cloud_client,
            on_cap_hit=lambda name: container.metrics_store().record_cap_hit(name),
        )

    def _turn_runner(self) -> RunAgentTurn:
        with self._lock:
            key = None if self._llm is not None else self._container.ask_key()
            if self._run_turn is None or key != self._key:
                try:
                    llm = self._llm if self._llm is not None else self._build_router()
                except LLMConfigError:
                    raise AskNotSetUp from None  # no key: a fixed answer, never the message
                # hosted: each person has their own daily share of the calls (Q204)
                person_cap = config.ask_person_daily_call_cap()
                self._run_turn = (
                    self._container.get_run_agent_turn(llm=llm)
                    if person_cap is None
                    else self._container.get_run_agent_turn(
                        llm=llm, person_daily_call_cap=person_cap
                    )
                )
                self._key = key
            return self._run_turn

    def is_set_up(self) -> bool:
        """True when a question could run: switched on, with a model key. Makes no model call and
        does not check that the key is still good."""
        if not config.ask_enabled():
            return False
        try:
            self._turn_runner()
        except AskNotSetUp:
            return False
        return True

    def ask(self, question: str, principal: Principal) -> AskResult:
        if not config.ask_enabled():
            raise AskNotSetUp
        run_turn = self._turn_runner()
        conversation = self._container.get_start_agent_conversation().execute()
        # The securities' versions are read BEFORE the turn runs (C3 S1): an edit proposal reads the
        # security while the turn runs, and a hand edit at any moment after this line, the rest of
        # the turn included, must make the confirm refuse. Read after the turn, a hand edit made
        # during it would be taken as the base and the confirm would overwrite it.
        versions_before = security_versions_snapshot(self._container)
        turn = run_turn.execute(conversation, question, principal)
        proposal = self.proposal_of(turn.turn_id)
        if proposal is not None and proposal.report_mode is CalculationMode.UPDATE:
            record_security_versions(self._container, turn.turn_id, proposal, versions_before)
        return AskResult(
            turn=turn,
            text=text_for(turn, proposal is not None),
            proposal=proposal,
        )

    def proposal_of(self, turn_id: str) -> ReportDTO | None:
        """The PENDING report this turn drafted (one change per question), or None."""
        pending = GetPendingReports(self._container.get_uow).execute()
        return next((r for r in pending if r.turn_id == turn_id), None)


def drafted_report_of_turn(
    container: Any, turn_id: str, asked_by: str
) -> tuple[str, CalculationMode] | None:
    """The id and kind of the report a turn drafted, whatever its status, but only when `asked_by`
    asked the turn. None for another person's turn, a turn that drafted nothing and a turn that
    does not exist: the caller cannot tell them apart, so a turn id cannot be probed."""
    from finhive_app.infrastructure.database.models import AgentTurnModel, ReportModel

    with container.get_uow() as uow:
        asker = (
            uow.session.query(AgentTurnModel.asked_by).filter(AgentTurnModel.id == turn_id).scalar()
        )
        if not asker or asker != asked_by:
            return None
        row = (
            uow.session.query(ReportModel.report_id, ReportModel.report_mode)
            .filter(ReportModel.turn_id == turn_id, ReportModel.actor == ReportActor.AGENT.value)
            .first()
        )
        return None if row is None else (row[0], CalculationMode(row[1]))


# ---- an edit is only confirmed if its security has not moved (Q197a) -----------------------------

# In the turn's encrypted trace: {reference_id: row_version}. A turn asked before the rename
# (Q207) holds it under the old key, and its draft must still be checked.
SECURITY_VERSIONS_KEY = "security_versions"
OLD_VERSIONS_KEY = "loan_versions"


def _refs_of(proposal: ReportDTO) -> list[str]:
    return sorted({r.reference_id for r in proposal.records if r.reference_id})


def security_versions_snapshot(container: Any) -> dict[str, int]:
    """`{reference_id: row_version}` of every row of both lists, as it is now (a deposit's id starts
    with D, so the two never clash). One query of two columns for each list: no row is loaded, so
    no name or amount is decrypted."""
    from finhive_app.infrastructure.database.models import DepositModel, SecurityModel

    with container.get_uow() as uow:
        return {
            ref: version
            for model in (SecurityModel, DepositModel)
            for ref, version in uow.session.query(model.reference_id, model.row_version)
        }


def record_security_versions(
    container: Any, turn_id: str, proposal: ReportDTO, versions_before: dict[str, int]
) -> None:
    """Remember, with the turn, the version of each security an edit proposal is about, as it was
    BEFORE the turn started (`versions_before`, C3 S1). The confirm compares it with the security's
    version then, so any hand edit since the question was asked refuses the confirm. A security that
    was not in the snapshot (made during the turn) is recorded with no version, which counts as
    moved. It lives in the turn's own encrypted trace (reference ids and integers only), so no
    schema changes, and only the web path writes it: the desktop's turns and approvals are
    untouched."""
    from finhive_app.infrastructure.database.models import AgentTurnModel

    refs = _refs_of(proposal)
    with container.get_uow() as uow:
        turn = uow.session.get(AgentTurnModel, turn_id)
        if turn is None or not refs:
            return
        versions = {ref: versions_before[ref] for ref in refs if ref in versions_before}
        turn.react_trace = {**turn.react_trace, SECURITY_VERSIONS_KEY: versions}
        uow.commit()


def security_version_check(turn_id: str, report_id: str, report_version: int) -> Any:
    """A check for the start of the approval's transaction: every security this edit names must still
    be at the version recorded before the question ran, else `SecurityMovedError` (409
    `edit_conflict`, with the report's version as `current_version` and the security's as
    `security_version`) and nothing changes. `report_version` is the `If-Match` the caller sent; the
    claim is rolled back, so it is still the report's current version. A security that is gone is left
    to the approval's own conflict answer; a version that was never recorded counts as moved (fail
    closed: ask again)."""

    def check(uow: Any) -> None:
        from finhive_app.infrastructure.database.models import (
            AgentTurnModel,
            DepositModel,
            ReportRecordModel,
            SecurityModel,
        )

        trace = uow.session.query(AgentTurnModel.react_trace).filter(
            AgentTurnModel.id == turn_id
        ).scalar()
        trace = trace or {}
        seen = trace.get(SECURITY_VERSIONS_KEY, trace.get(OLD_VERSIONS_KEY, {}))
        refs = [
            ref
            for (ref,) in uow.session.query(ReportRecordModel.reference_id).filter(
                ReportRecordModel.report_id == report_id, ReportRecordModel.reference_id.isnot(None)
            )
        ]
        for model in (SecurityModel, DepositModel):
            for ref, now in uow.session.query(model.reference_id, model.row_version).filter(
                model.reference_id.in_(refs)
            ):
                if seen.get(ref) != now:
                    raise SecurityMovedError(report_version, now)

    return check
