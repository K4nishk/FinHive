"""`/api/agent`: Ask FinHive on the web (lane ASK-WEB, Q197) and AF4, the thumbs under an answer
(wave 3, lane W-F; Q40, KCH-191).

`POST /api/agent/turns` asks one question and answers it (`ask_service.py`). Every signed-in role
may ask. A change is only ever a PROPOSAL: the answer carries the PENDING report Ask FinHive
drafted, and nothing in the ledger moves until it is confirmed. A role that may decide a
report can `POST /api/agent/turns/{turn_id}/confirm` it, with the report's version in
`If-Match`, through the same use case as `POST /api/approvals/{id}/approve`; `.../cancel` rejects
it. Who may is "as by hand" (Q197a, `confirm_policy.py`): a role that could make the same change
on the normal route, so a bookkeeper confirms a new security or an edit, the owner anything else.
A viewer is offered no change tool at all. With no model key, or with the hosted
switch off, the answer is a plain 503 `ask_not_set_up`; at the daily call cap (Q21) it is 429
`daily_limit_reached`, at the monthly cap 429 `monthly_limit_reached`; locked while the question ran, 423
`key_locked`. No question, answer, name
or amount is logged, counted or put in an error body.

`POST /api/agent/turns/{turn_id}/feedback` rates one turn and answers 204. Every signed-in
role may rate, because a person can rate only the turns they asked: another person's turn is
404, the same answer as a turn that does not exist, so a turn id cannot be probed. Rating
again changes the rating. The note is NPI: it is stored encrypted and never reaches a log
line, a metric or an error body.
"""

from __future__ import annotations

import threading
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Request, Response

from finhive_app import config
from finhive_app.api.ask_service import (
    AskNotSetUp,
    AskService,
    drafted_report_of_turn,
    seconds_until_the_daily_cap_resets,
    security_version_check,
)
from finhive_app.api.ask_throttle import AskThrottle
from finhive_app.api.concurrency import WRITE_ERRORS, IfMatchDep
from finhive_app.api.confirm_policy import ConfirmPolicy
from finhive_app.api.deps import ContainerDep, PrincipalDep
from finhive_app.api.errors import problem_response
from finhive_app.api.models.agent import (
    AskRequest,
    AskResponse,
    AskStatusResponse,
    FeedbackRequest,
)
from finhive_app.api.models.approvals import (
    APPROVAL_ACTION_ERRORS,
    ApprovalActionResult,
    ApproveResult,
)
from finhive_app.api.models.common import Problem
from finhive_app.api.models.reports import approval_response
from finhive_app.api.routers import approvals as approvals_routes
from finhive_app.api.routers.auth import throttle_client
from finhive_app.api.routers.reports import role_lookup
from finhive_app.application.agent.trace import TurnOutcome
from finhive_app.application.interfaces.identity import require
from finhive_app.application.use_cases.agent.record_answer_feedback import (
    InvalidFeedbackError,
    TurnNotFoundError,
)
from finhive_app.domain.value_objects.status import CalculationMode
from finhive_app.infrastructure.security.key_provider import KeyConfigurationError

router = APIRouter(prefix="/api/agent", tags=["agent"])

# A turn id is a UUID (hex or dashed). Anything else cannot be one of ours.
TurnIdPath = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,36}$", max_length=36)]

_ASK_ERRORS: dict[int | str, dict] = {
    401: {"model": Problem, "description": "Not signed in"},
    429: {
        "model": Problem,
        "description": "`rate_limited` (hosted: too many questions in a minute), "
        "`daily_limit_reached` (the daily model-call cap, Q21; `Retry-After` is the seconds to "
        "IST midnight), `personal_limit_reached` (this person's own share of the day's calls, "
        "Q204; same `Retry-After`) or `monthly_limit_reached` (the monthly spending cap). A "
        "question that had already drafted a change before it hit a cap answers 200 with the "
        "draft instead",
    },
    503: {
        "model": Problem,
        "description": "`ask_not_set_up`: Ask FinHive is switched off here or has no model key. "
        "`ask_unavailable`: the model service did not answer (unless the question had already "
        "drafted a change: then 200, with the draft)",
    },
}

_FEEDBACK_ERRORS: dict[int | str, dict] = {
    401: {"model": Problem, "description": "Not signed in"},
    404: {"model": Problem, "description": "None of your answers has that id"},
}


@router.post(
    "/turns/{turn_id}/feedback",
    status_code=204,
    response_class=Response,
    responses=_FEEDBACK_ERRORS,
)
def rate_turn(
    turn_id: TurnIdPath, body: FeedbackRequest, container: ContainerDep, principal: PrincipalDep
) -> Response:
    try:
        container.get_record_answer_feedback().execute(turn_id, body.rating, body.note, principal)
    except TurnNotFoundError:
        raise HTTPException(status_code=404) from None
    except InvalidFeedbackError:
        return problem_response(422, "validation_failed", "The request is not valid")
    return Response(status_code=204)


# ---- Ask FinHive -------------------------------------------------------------------------

_service_lock = threading.Lock()


def ask_service(request: Request, container: ContainerDep) -> AskService:
    """The app's one `AskService`, built on first use and kept on `app.state` (a test may put
    its own there first, with a fake router)."""
    service = getattr(request.app.state, "ask_service", None)
    if service is None:
        with _service_lock:
            service = getattr(request.app.state, "ask_service", None)
            if service is None:
                service = request.app.state.ask_service = AskService(container)
    return service


def confirm_policy(request: Request) -> ConfirmPolicy:
    """Who may confirm which kind of proposal, read from the app's own routes (Q197a)."""
    policy = getattr(request.app.state, "confirm_policy", None)
    if policy is None:
        policy = request.app.state.confirm_policy = ConfirmPolicy(request.app)
    return policy


def _ask_throttle(request: Request) -> AskThrottle:
    throttle = getattr(request.app.state, "ask_throttle", None)
    if throttle is None:
        with _service_lock:
            throttle = getattr(request.app.state, "ask_throttle", None)
            if throttle is None:
                throttle = request.app.state.ask_throttle = AskThrottle()
    return throttle


@router.get(
    "/status",
    response_model=AskStatusResponse,
    responses={401: {"model": Problem, "description": "Not signed in"}},
)
def ask_status(
    request: Request, container: ContainerDep, _principal: PrincipalDep
) -> AskStatusResponse:
    """Whether Ask FinHive is set up here, so the panel can say so before a question is typed.
    Every signed-in role may read it. No model call is made."""
    return AskStatusResponse(set_up=ask_service(request, container).is_set_up())


@router.post("/turns", response_model=AskResponse, responses=_ASK_ERRORS)
def ask(
    request: Request, body: AskRequest, container: ContainerDep, principal: PrincipalDep
) -> Any:
    """Ask one question. Every signed-in role may; a viewer is offered no change tool. A change
    Ask FinHive drafts comes back as `proposal` and has NOT happened."""
    if not config.ask_enabled():  # hosted and not switched on: no credit is spent, nothing runs
        return problem_response(503, "ask_not_set_up", "Ask FinHive is not set up")
    if config.hosted_mode():
        wait = _ask_throttle(request).begin(principal.user_id, throttle_client(request))
        if wait is not None:
            return problem_response(
                429, "rate_limited", "Too many questions", headers={"Retry-After": str(wait)}
            )
    service = ask_service(request, container)
    try:
        result = service.ask(body.question, principal)
    except AskNotSetUp:
        return problem_response(503, "ask_not_set_up", "Ask FinHive is not set up")
    except KeyConfigurationError:  # locked while the question ran: the key is forgotten
        return problem_response(423, "key_locked", "FinHive is locked: its key is not there")
    outcome = result.turn.outcome
    # A turn that drafted a change and THEN hit a cap or an outage still answers 200 with the
    # draft (C3 N1): a 429 or 503 would hide a pending proposal the person cannot see or cancel.
    # The fixed sentence says why it stopped; the next question meets the cap's own 429.
    if result.proposal is None:
        if outcome is TurnOutcome.DAILY_CAP_REACHED:
            personal = result.turn.daily_cap_scope == "person"
            return problem_response(
                429,
                "personal_limit_reached" if personal else "daily_limit_reached",
                "You have used your calls for today"
                if personal
                else "The daily limit for the AI service is reached",
                headers={"Retry-After": str(seconds_until_the_daily_cap_resets())},
            )
        if outcome is TurnOutcome.SPEND_CAP_REACHED:
            return problem_response(
                429, "monthly_limit_reached", "The monthly limit for the AI service is reached"
            )
        if outcome is TurnOutcome.LLM_ERROR:
            return problem_response(503, "ask_unavailable", "The assistant is unavailable")
    proposal = (
        approval_response(result.proposal, role_lookup(container)) if result.proposal else None
    )
    return AskResponse(
        turn_id=result.turn.turn_id,
        outcome=outcome,
        answer=result.text,
        proposal=proposal,
        can_confirm=bool(
            result.proposal
            and confirm_policy(request).may_confirm(principal.role, result.proposal.report_mode)
        ),
    )


_DECISION_ERRORS: dict[int | str, dict] = {
    **APPROVAL_ACTION_ERRORS,
    **WRITE_ERRORS,
    404: {"model": Problem, "description": "None of your questions drafted a change with that id"},
}


def _drafted_report(
    request: Request, container: Any, turn_id: str, principal: Any
) -> tuple[str, CalculationMode]:
    """The report id of the change this person's question drafted, if their role may decide that
    kind of change (as by hand, Q197a). 403 for a role that could decide none, so it learns
    nothing about turns; 404 for anything that is not this person's draft; 403 for a kind this
    role could not make itself."""
    policy = confirm_policy(request)
    require(principal, policy.lowest_role())
    drafted = drafted_report_of_turn(container, turn_id, principal.user_id)
    if drafted is None:
        raise HTTPException(status_code=404)
    report_id, mode = drafted
    require(principal, policy.role_for(mode))
    return report_id, mode


@router.post("/turns/{turn_id}/confirm", response_model=ApproveResult, responses=_DECISION_ERRORS)
def confirm_proposal(
    request: Request,
    turn_id: TurnIdPath,
    principal: PrincipalDep,
    version: IfMatchDep,
    container: ContainerDep,
    response: Response,
) -> Any:
    """Confirm the change this question drafted: the securities change as the report says. The same
    checks as `POST /api/approvals/{id}/approve` (the report's `If-Match` version, still pending, no
    conflict with another pending report; it never forces), and the role a person would need to
    make the same change by hand: a bookkeeper confirms a new security or an edit, the owner anything
    else."""
    report_id, mode = _drafted_report(request, container, turn_id, principal)
    return approvals_routes.approve_report_as(
        principal,
        report_id,
        version,
        container,
        response,
        None,
        # an edit is refused (409 edit_conflict, nothing changes) if its security moved since the
        # proposal was made
        also_check=(
            security_version_check(turn_id, report_id, version)
            if mode is CalculationMode.UPDATE
            else None
        ),
    )


@router.post(
    "/turns/{turn_id}/cancel", response_model=ApprovalActionResult, responses=_DECISION_ERRORS
)
def cancel_proposal(
    request: Request,
    turn_id: TurnIdPath,
    principal: PrincipalDep,
    version: IfMatchDep,
    container: ContainerDep,
    response: Response,
) -> Any:
    """Cancel the change this question drafted: the report is rejected and the securities do not
    change (the same use case as `POST /api/approvals/{id}/reject`)."""
    report_id, _ = _drafted_report(request, container, turn_id, principal)
    return approvals_routes.reject(
        principal=principal,
        report_id=report_id,
        version=version,
        container=container,
        response=response,
    )
