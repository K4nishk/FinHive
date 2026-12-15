"""Account settings (lane W-ACCT; decisions Q134 to Q138, Q145, Q150, Q152, Q153).

- `GET  /api/account`: the signed-in user's number, role and any pending password's expiry.
- `POST /api/account/password`: the user's own change. The server generates the new password
  (Q135: 5 EFF words, or 24 random characters), stores only its argon2 hash as PENDING (Q136) and
  answers it ONCE. The current password must be given; a wrong one is 400 (not 401, which the web
  reads as a lost session) and counts against the same per-account throttle as a failed sign-in.
- `POST /api/account/password/saved`: the user confirms they saved it. Its first sign-in then
  makes it current and ends the user's other sessions (Q152); unconfirmed, it goes after 24 h.
- `GET  /api/account/team` (owner): the members of the owner's organisation.
- `POST /api/account/team/{user_id}/password` (owner): an immediate reset of the bookkeeper's or
  the viewer's password (Q153), answered ONCE. The owner's own password changes under "Your
  password"; a user of another organisation is 404.

A generated password is in one response body only (no-store, like every API answer). It is never
logged, put in a URL, an error body or a metric (rule 9). Audit lines name the user NUMBER only
(Q150), written by the provider. Local sign-in only: another provider is 409 (Supabase-mode
changes are out of scope).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from loan_manager.api.deps import ContainerDep, OwnerDep, PrincipalDep
from loan_manager.api.errors import problem_response
from loan_manager.api.models.common import Problem
from loan_manager.api.routers.auth import (
    _VERIFY_SLOTS,
    BUSY_RETRY_AFTER_S,
    MAX_PASSWORD_CHARS,
    _too_many,
    sign_in_throttle,
)
from loan_manager.application.interfaces.identity import InvalidCredentialsError, Role
from loan_manager.infrastructure.auth import passphrase
from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider

router = APIRouter(prefix="/api/account", tags=["account"])
logger = logging.getLogger(__name__)

RESETTABLE = (Role.BOOKKEEPER, Role.VIEWER)
Kind = Literal["words", "random"]


class AccountResponse(BaseModel):
    user_number: int = Field(ge=1, description="This account's number, as audit lines name it")
    role: Role
    pending_expires_at: datetime | None = Field(
        description="A new password waits for its first sign-in until then; null when none"
    )


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_CHARS)
    kind: Kind = "words"


class PasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Kind = "words"


class GeneratedPasswordResponse(BaseModel):
    """Shown once (Q137): the web keeps it in memory while its dialog is open, never in storage."""

    password: str
    expires_at: datetime | None = Field(
        description="Own change: when the pending password goes if it is not used. Reset: null"
    )


class TeamMember(BaseModel):
    user_id: str
    user_number: int = Field(ge=1)
    email: str
    role: Role
    can_reset: bool


class TeamResponse(BaseModel):
    members: list[TeamMember]


_AUTH = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "Your role cannot do this"},
}
_LOCAL_ONLY = {"model": Problem, "description": "Only the app's own sign-in can change passwords"}


def _local(container) -> LocalIdentityProvider | None:
    provider = container.identity_provider()
    return provider if isinstance(provider, LocalIdentityProvider) else None


def _unsupported() -> JSONResponse:
    return problem_response(
        409, "unsupported_provider", "Passwords are changed in your sign-in provider"
    )


def _when(stamp: int | None) -> datetime | None:
    return datetime.fromtimestamp(stamp, UTC) if stamp is not None else None


@router.get("", response_model=AccountResponse, responses=_AUTH, summary="My account")
def read_account(
    principal: PrincipalDep, container: ContainerDep
) -> AccountResponse | JSONResponse:
    provider = _local(container)
    if provider is None:
        return _unsupported()
    return AccountResponse(
        user_number=provider.user_number(principal.user_id) or 1,
        role=principal.role,
        pending_expires_at=_when(provider.pending_expires_at(principal.user_id)),
    )


@router.post(
    "/password",
    response_model=GeneratedPasswordResponse,
    responses={
        **_AUTH,
        400: {"model": Problem, "description": "The current password is wrong (`wrong_password`)"},
        409: _LOCAL_ONLY,
        429: {"model": Problem, "description": "Too many wrong passwords; wait `Retry-After`"},
    },
    summary="Change my password",
)
def change_password(
    body: PasswordChangeRequest,
    request: Request,
    principal: PrincipalDep,
    container: ContainerDep,
) -> GeneratedPasswordResponse | JSONResponse:
    provider = _local(container)
    if provider is None:
        return _unsupported()
    if not _VERIFY_SLOTS.acquire(blocking=False):  # argon2 holds 64 MiB a check (W-S review S2)
        return _too_many(BUSY_RETRY_AFTER_S)
    try:
        throttle = sign_in_throttle(request)
        client = request.client.host if request.client else ""
        wait, stamp = throttle.begin(client, principal.email)
        if stamp is None:
            logger.warning("password_change_locked_out")
            return _too_many(wait or BUSY_RETRY_AFTER_S)
        new = passphrase.generate_password(body.kind)
        try:
            expires_at = provider.start_password_change(
                principal.user_id, body.current_password, new
            )
        except InvalidCredentialsError:
            logger.warning("password_change_refused")  # counted by `begin`, like a sign-in
            return problem_response(400, "wrong_password", "Your current password is not right")
        except BaseException:
            throttle.abandon(client, principal.email, stamp)
            raise
        throttle.succeed(client, principal.email, stamp)
    finally:
        _VERIFY_SLOTS.release()
    return GeneratedPasswordResponse(password=new, expires_at=_when(expires_at))


@router.post(
    "/password/saved",
    status_code=204,
    responses={
        **_AUTH,
        409: {"model": Problem, "description": "No new password is waiting (`nothing_pending`)"},
    },
    summary="I saved my new password",
)
def confirm_saved(principal: PrincipalDep, container: ContainerDep) -> Response:
    provider = _local(container)
    if provider is None:
        return _unsupported()
    if not provider.confirm_pending_saved(principal.user_id):
        return problem_response(409, "nothing_pending", "No new password is waiting")
    return Response(status_code=204)


@router.get(
    "/team",
    response_model=TeamResponse,
    responses={**_AUTH, 409: _LOCAL_ONLY},
    summary="My team (owner)",
)
def read_team(principal: OwnerDep, container: ContainerDep) -> TeamResponse | JSONResponse:
    provider = _local(container)
    if provider is None:
        return _unsupported()
    members = []
    for membership in container.memberships().members_of(principal.org_id):
        number, email = provider.user_number(membership.user_id), provider.email_of(
            membership.user_id
        )
        if number is None or email is None:
            continue  # a membership with no local account cannot sign in here
        members.append(
            TeamMember(
                user_id=membership.user_id,
                user_number=number,
                email=email,
                role=membership.role,
                can_reset=membership.role in RESETTABLE and membership.active,
            )
        )
    return TeamResponse(members=sorted(members, key=lambda m: m.user_number))


@router.post(
    "/team/{user_id}/password",
    response_model=GeneratedPasswordResponse,
    responses={
        **_AUTH,
        404: {"model": Problem, "description": "No such member of your organisation"},
        409: {
            "model": Problem,
            "description": "That member's password is not reset here (`not_resettable`), or "
            "another sign-in provider is used",
        },
    },
    summary="Reset a team member's password (owner)",
)
def reset_password(
    user_id: str,
    body: PasswordResetRequest,
    principal: OwnerDep,
    container: ContainerDep,
) -> GeneratedPasswordResponse | JSONResponse:
    provider = _local(container)
    if provider is None:
        return _unsupported()
    member = next(
        (m for m in container.memberships().members_of(principal.org_id) if m.user_id == user_id),
        None,
    )
    if member is None or provider.user_number(user_id) is None:
        return problem_response(404, "not_found", "No such member")
    if member.role not in RESETTABLE:
        return problem_response(
            409, "not_resettable", "Change the owner's password under Your password"
        )
    new = passphrase.generate_password(body.kind)
    provider.reset_password(user_id, new)
    return GeneratedPasswordResponse(password=new, expires_at=None)


__all__ = ["router"]
