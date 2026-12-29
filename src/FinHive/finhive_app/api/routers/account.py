"""Account settings (lane W-ACCT; decisions Q134 to Q138, Q145, Q150, Q152, Q153).

- `GET  /api/account`: the signed-in user's number, role and any pending password's expiry.
- `POST /api/account/password`: the user's own change. The server generates the new password
  (Q135: 5 EFF words, or 24 random characters), stores only its argon2 hash as PENDING (Q136) and
  answers it ONCE. The current password must be given; a wrong one is 400 (not 401, which the web
  reads as a lost session) and counts against the same per-account throttle as a failed sign-in.
- `POST /api/account/password/saved`: the user confirms they saved it. Its first sign-in then
  makes it current and ends the user's other sessions (Q152); unconfirmed, it goes after 24 h.
- `GET  /api/account/team` (owner): the members of the owner's organisation.
- `POST /api/account/team` (owner; Q226): add a bookkeeper or a viewer, never an
  owner. The server makes a temporary password, answered ONCE; its first use must change it (as
  must a reset one). An email that exists is 409 `email_exists`.
- `POST /api/account/team/{user_id}/off` and `/on` (owner; Q226): switch a bookkeeper or a
  viewer off or on. Off ends their sessions at once and their sign-in answers like a wrong password.
  Add and switch ask for the owner's own password, with the reset's limit on tries (step-up).
- `POST /api/account/team/{user_id}/password` (owner): an immediate reset of the bookkeeper's or
  the viewer's password (Q153), answered ONCE. The owner's own password changes under "Your
  password"; a user of another organisation is 404. The owner's current password comes first
  (Q182, step-up): a browser left signed in must not hand over a team account.

The encryption key (owner only; Q139 to Q149):

- `GET  /api/account/key`: where the key lives (key file, or `.env`), its version, the last and
  next rotation dates and the banner (14 days before the due date, overdue, or "set in .env").
  On a hosted server ledger (Q199) the due date is a year after the last rotation, `days_left`
  counts down to it, and the banner is `due_30`, `due_7`, `due_2` or `overdue`.
- `POST /api/account/key/rotate`: "Rotate now" (`key_rotation.rotate`): a backup first, then
  every encrypted value moves to a new key; the web sign-in key rotates with it, so every web
  session ends (the owner signs in again). A key from the environment is 409; another FinHive
  process open (or none seen, review N1) is 409; a failed backup is 503 and nothing changed; a
  re-encryption that fails after the key file moved is 503 `reencrypt_pending` (restart).
- `GET  /api/account/key/reminders` and `PUT /api/account/key/reminders` (Q199, hosted only): the
  addresses that get the rotation reminder emails (30, 7 and 2 days before, and overdue). The
  PUT replaces the whole list (at most 5; lower case; bad ones are 400 `invalid_address` or
  `too_many_addresses`; another ledger is 409 `not_hosted`). The addresses are personal data:
  encrypted in the ledger, only in request and response BODIES, never in a URL, a log line or an
  error body; the audit line names the user number and the count.
- `POST /api/account/key/backup`: the key file encrypted under a new 6-word passphrase; the file
  text and the passphrase are answered ONCE (the web saves the file and shows the words). The
  owner's current password comes first (Q182): file plus passphrase is the master key in clear.
- `POST /api/account/key/backup/saved`: the owner wrote down the words ("I wrote down the 6
  words"). Only this clears `backup_due` (Q183, review N4): a download alone may have left the
  owner with a file they cannot open.

Step-up (Q182): a wrong owner password is 400 `wrong_password`, counts against the same
per-account throttle as a failed sign-in and `/password` (429 once locked out), and writes an
audit line with the user number only ("key backup refused for user 1: wrong password").

A generated password is in one response body only (no-store, like every API answer). It is never
logged, put in a URL, an error body or a metric (rule 9). Audit lines name the user NUMBER only
(Q150), written by the provider.

With Supabase sign-in (Q230) the same routes ask Supabase, through `container.password_service()`:

- `/password` only checks the current password and answers a generated one: nothing changes and
  nothing is kept. `/password/saved` sends both back and makes the change; every session of the
  user then ends. The new password must have the shape FinHive makes, else 409 `password_refused`.
- Adding a member and a reset need the server's Supabase admin key, else 409 `team_key_missing`.
  Off and on need no key: they switch the membership, which every request checks.
- A step-up is checked at Supabase, with the same limit on tries. No answer from Supabase is 503
  `signin_unavailable`: never `wrong_password`, and never counted as a wrong try.
- A user number is the place in the organisation's member list; audit lines say `user u-<8 hex>`.

The key backup and the key's place stay local sign-in only (409 `unsupported_provider`).
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Literal

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from finhive_app.api.deps import ContainerDep, OwnerDep, PrincipalDep
from finhive_app.api.errors import ledger_busy_problem, problem_response
from finhive_app.api.models.common import Problem
from finhive_app.api.routers.auth import (
    _OUTSIDE_SLOTS,
    _VERIFY_SLOTS,
    BUSY_RETRY_AFTER_S,
    MAX_PASSWORD_CHARS,
    _too_many,
    sign_in_throttle,
    throttle_client,
)
from finhive_app.application.interfaces.identity import (
    AccountMissingError,
    EmailRefusedError,
    InvalidCredentialsError,
    Membership,
    PasswordChangeUnknownError,
    PasswordRefusedError,
    PasswordService,
    Role,
    SignInServiceError,
    TeamKeyMissingError,
)
from finhive_app.infrastructure.auth import passphrase
from finhive_app.infrastructure.auth.local_provider import (
    AccountExistsError,
    LocalIdentityProvider,
)
from finhive_app.infrastructure.security.security_log import (
    KEY_BACKUP,
    KEY_REPLACED,
    PASSWORD_CHANGED,
    TEAM_CHANGED,
    note,
)

router = APIRouter(prefix="/api/account", tags=["account"])
logger = logging.getLogger(__name__)

RESETTABLE = (Role.BOOKKEEPER, Role.VIEWER)
Kind = Literal["words", "random"]
_EMAIL = re.compile(r"\s*[^@\s]+@[^@\s]+\s*")


class AccountResponse(BaseModel):
    user_number: int = Field(ge=1, description="This account's number, as audit lines name it")
    role: Role
    pending_expires_at: datetime | None = Field(
        description="A new password waits for its first sign-in until then; null when none"
    )
    sign_in: Literal["finhive", "supabase"] = Field(
        default="finhive",
        description="Who keeps the passwords. `supabase`: a new password starts only when "
        "`/password/saved` sends it back, and every session of the user then ends",
    )


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_CHARS)
    kind: Kind = "words"


class PasswordSavedRequest(BaseModel):
    """Supabase sign-in only: nothing was changed or kept until the user saved it (Q230)."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_CHARS)
    new_password: str = Field(
        min_length=1, max_length=MAX_PASSWORD_CHARS, description="The one `/password` answered"
    )


class PasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(
        min_length=1, max_length=MAX_PASSWORD_CHARS, description="The OWNER's own password"
    )
    kind: Kind = "words"


class KeyBackupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(
        min_length=1, max_length=MAX_PASSWORD_CHARS, description="The owner's own password"
    )


class GeneratedPasswordResponse(BaseModel):
    """Shown once (Q137): the web keeps it in memory while its dialog is open, never in storage."""

    password: str
    expires_at: datetime | None = Field(
        description="Own change: when the pending password goes if it is not used. Reset: null"
    )


class MemberAddRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=254, description="A malformed one is 400 `invalid_address`")
    role: Literal["bookkeeper", "viewer"] = Field(description="Never owner: there is one")
    current_password: str = Field(
        min_length=1, max_length=MAX_PASSWORD_CHARS, description="The OWNER's own password"
    )
    kind: Kind = "words"


class MemberSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(
        min_length=1, max_length=MAX_PASSWORD_CHARS, description="The OWNER's own password"
    )


class TeamMember(BaseModel):
    user_id: str
    user_number: int = Field(ge=1)
    email: str | None = Field(
        description="Null when the sign-in service cannot be asked (no admin key, or no answer)"
    )
    role: Role
    can_reset: bool
    active: bool = Field(description="False when switched off: they cannot sign in")
    can_switch: bool = Field(description="True when they can be switched off or on")


class TeamResponse(BaseModel):
    members: list[TeamMember]
    can_add: bool = Field(
        default=True,
        description="False when the server has no Supabase admin key: adding a member and a reset "
        "then answer 409 `team_key_missing`",
    )


_AUTH = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "Your role cannot do this"},
}
_NO_SERVICE = {
    "model": Problem,
    "description": "The sign-in provider keeps its own passwords (`unsupported_provider`)",
}
_UNAVAILABLE = {
    "model": Problem,
    "description": "Supabase sign-in: no answer from it (`signin_unavailable`). Not counted as a "
    "wrong password",
}


def _local(container) -> LocalIdentityProvider | None:
    provider = container.identity_provider()
    return provider if isinstance(provider, LocalIdentityProvider) else None


def _who(container, user_id: str) -> str:
    """Who, for an audit line: `user 3` for the local provider (its own number), else `user u-`
    and 8 hex characters of a hash of the sign-in id (Supabase: a UUID that is not a number). The
    same person always gets the same label; it is never an email or the id itself (rule 9). C3
    N3: the line used to say `user 0` for everyone signed in through Supabase."""
    provider = _local(container)
    number = provider.user_number(user_id) if provider is not None else None
    if number is not None:
        return f"user {number}"
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    return f"user u-{digest[:8]}"


def _unsupported() -> JSONResponse:
    return problem_response(
        409, "unsupported_provider", "Passwords are changed in your sign-in provider"
    )


_WRONG_PASSWORD = {
    "model": Problem,
    "description": "The current password is wrong (`wrong_password`)",
}
_THROTTLED = {"model": Problem, "description": "Too many wrong passwords; wait `Retry-After`"}
_CHANGE_THROTTLED = {
    "model": Problem,
    "description": "Too many wrong passwords (`rate_limited`), or another change of this password "
    "is under way and may succeed (`password_change_busy`); wait `Retry-After`",
}


def _checked(
    request: Request, principal, check: Callable[[], bool], slots: threading.BoundedSemaphore
) -> JSONResponse | None:
    """Run `check` (is this the signed-in person's own password?) under the sign-in throttle and
    the slot limit. None when it is right; otherwise the answer to send: 400 `wrong_password`,
    counted like a failed sign-in, or 429. An error in `check` is not a verdict, so not counted."""
    if not slots.acquire(blocking=False):
        return _too_many(BUSY_RETRY_AFTER_S)
    try:
        throttle = sign_in_throttle(request)
        client = throttle_client(request)
        wait, stamp = throttle.begin(client, principal.email)
        if stamp is None:
            logger.warning("step_up_locked_out")
            return _too_many(wait or BUSY_RETRY_AFTER_S)
        try:
            right = check()
        except BaseException:
            throttle.abandon(client, principal.email, stamp)
            raise
        if not right:  # counted by `begin`, like a failed sign-in
            return problem_response(400, "wrong_password", "Your current password is not right")
        throttle.succeed(client, principal.email, stamp)
    finally:
        slots.release()
    return None


def _step_up(
    request: Request,
    principal,
    provider: LocalIdentityProvider,
    password: str,
    refused_line: str,
) -> JSONResponse | None:
    """Q182: check the signed-in owner's own password before a route that hands over a secret.
    See `_checked` for the answers. `refused_line` takes the user NUMBER only."""

    def check() -> bool:
        right = provider.check_password(principal.user_id, password)
        if not right:
            logger.warning(refused_line, provider.user_number(principal.user_id) or 0)
        return right

    return _checked(request, principal, check, _VERIFY_SLOTS)  # argon2 holds 64 MiB a check


def _service_step_up(
    request: Request, principal, container, service: PasswordService, password: str, what: str
) -> JSONResponse | None:
    """`_step_up` with Supabase sign-in: Supabase checks the password."""

    def check() -> bool:
        right = service.password_is_right(principal.user_id, principal.email, password)
        if not right:
            who = _who(container, principal.user_id)
            logger.warning("%s refused for %s: wrong password", what, who)
        return right

    return _checked(request, principal, check, _OUTSIDE_SLOTS)


_changing: set[str] = set()  # user ids whose password is being changed or reset at Supabase
_changing_lock = threading.Lock()


@contextmanager
def _only_change(user_id: str) -> Iterator[bool]:
    """One password change per person at a time (one process serves the ledger), or an own change
    could clear the must-change flag of a reset. False: another is under way, so answer `_busy`. It
    never waits: a pile of waiting requests would hold the worker threads."""
    with _changing_lock:
        free = user_id not in _changing
        if free:
            _changing.add(user_id)
    try:
        yield free
    finally:
        if free:
            with _changing_lock:
                _changing.discard(user_id)


def _busy() -> JSONResponse:
    """Not `rate_limited`: the change under way may succeed, so nobody may say that the old
    password still works."""
    return problem_response(
        429,
        "password_change_busy",
        "Another change of this password is under way",
        headers={"Retry-After": str(BUSY_RETRY_AFTER_S)},
    )


def _when(stamp: int | None) -> datetime | None:
    return datetime.fromtimestamp(stamp, UTC) if stamp is not None else None


@router.get(
    "",
    response_model=AccountResponse,
    response_model_exclude_unset=True,  # `sign_in` is sent with Supabase sign-in only
    responses={**_AUTH, 409: _NO_SERVICE},
    summary="My account",
)
def read_account(
    principal: PrincipalDep, container: ContainerDep
) -> AccountResponse | JSONResponse:
    provider = _local(container)
    if provider is None:
        service = container.password_service()
        if service is None:
            return _unsupported()
        members = container.memberships().members_of(principal.org_id)
        place = next((n for n, m in enumerate(members, 1) if m.user_id == principal.user_id), 1)
        return AccountResponse(
            user_number=place,
            role=principal.role,
            pending_expires_at=None,
            sign_in="supabase",
        )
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
        409: _NO_SERVICE,
        429: _THROTTLED,
        503: _UNAVAILABLE,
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
        service = container.password_service()
        if service is None:
            return _unsupported()
        refusal = _service_step_up(
            request, principal, container, service, body.current_password, "password change"
        )
        if refusal is not None:
            return refusal
        # Nothing changed and nothing is kept: `/password/saved` sends it back and makes the change.
        return GeneratedPasswordResponse(
            password=passphrase.generate_password(body.kind), expires_at=None
        )
    if not _VERIFY_SLOTS.acquire(blocking=False):  # argon2 holds 64 MiB a check (W-S review S2)
        return _too_many(BUSY_RETRY_AFTER_S)
    try:
        throttle = sign_in_throttle(request)
        client = throttle_client(request)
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
        400: {
            "model": Problem,
            "description": "Supabase sign-in: the current password is wrong (`wrong_password`), or "
            "the body is missing (`bad_request`)",
        },
        409: {
            "model": Problem,
            "description": "No new password is waiting (`nothing_pending`), or Supabase or "
            "FinHive refused the new password (`password_refused`)",
        },
        429: _CHANGE_THROTTLED,
        500: {
            "model": Problem,
            "description": "Supabase sign-in: the new password IS set, but FinHive could not "
            "finish (`password_changed_unfinished`): sign in again with the new password",
        },
        503: _UNAVAILABLE,
    },
    summary="I saved my new password",
)
def confirm_saved(
    request: Request,
    principal: PrincipalDep,
    container: ContainerDep,
    body: PasswordSavedRequest | None = None,
) -> Response:
    provider = _local(container)
    if provider is None:
        service = container.password_service()
        if service is None:
            return _unsupported()
        if body is None:
            return problem_response(400, "bad_request", "Send the current and the new password")
        with _only_change(principal.user_id) as free:
            if not free:
                return _busy()
            return _change_at_service(body, request, principal, container, service)
    if not provider.confirm_pending_saved(principal.user_id):
        return problem_response(409, "nothing_pending", "No new password is waiting")
    note(container, PASSWORD_CHANGED, principal.user_id)
    return Response(status_code=204)


def _change_at_service(
    body: PasswordSavedRequest, request: Request, principal, container, service: PasswordService
) -> Response:
    """Supabase sign-in: the user's own change, once they saved the password `/password` gave."""
    if not passphrase.is_generated(body.new_password):
        raise PasswordRefusedError("not a generated password")
    who = _who(container, principal.user_id)

    def change() -> bool:
        try:
            service.change_own_password(
                principal.user_id, principal.email, body.current_password, body.new_password
            )
        except InvalidCredentialsError:
            logger.warning("password change refused for %s: wrong password", who)
            return False
        return True

    try:
        refusal = _checked(request, principal, change, _OUTSIDE_SLOTS)
    except PasswordChangeUnknownError:  # it may be set: end the old sessions here all the same
        logger.error("password change by %s got no clear answer", who)
        container.memberships().set_signed_in_after(
            principal.user_id, principal.org_id, service.now()
        )
        raise
    if refusal is not None:
        return refusal
    # The password HAS changed: try both writes, and never answer as if nothing had happened.
    memberships = container.memberships()
    finished = True
    for write, value in (
        (memberships.set_signed_in_after, service.now()),
        (memberships.set_must_change, False),
    ):
        try:
            write(principal.user_id, principal.org_id, value)
        except Exception as exc:  # noqa: BLE001 - a fixed answer; the type only goes to the log
            logger.error("password_change_unfinished (%s)", type(exc).__name__)
            finished = False
    logger.warning("password changed by %s", who)
    note(container, PASSWORD_CHANGED, principal.user_id)
    if not finished:
        return problem_response(
            500,
            "password_changed_unfinished",
            "Your new password is set, but FinHive could not finish. Sign in again with it",
        )
    return Response(status_code=204)


@router.get(
    "/team",
    response_model=TeamResponse,
    responses={**_AUTH, 409: _NO_SERVICE},
    summary="My team (owner)",
)
def read_team(principal: OwnerDep, container: ContainerDep) -> TeamResponse | JSONResponse:
    provider = _local(container)
    if provider is None:
        service = container.password_service()
        if service is None:
            return _unsupported()
        return _service_team(principal, container, service)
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
                active=membership.active,
                can_switch=membership.role in RESETTABLE,
            )
        )
    return TeamResponse(members=sorted(members, key=lambda m: m.user_number))


def _service_team(principal, container, service: PasswordService) -> TeamResponse:
    """The team with Supabase sign-in. The emails are Supabase's: one that cannot be read is null,
    and after the first call with no answer the rest are not asked, so an outage costs one wait."""
    ready = service.team_ready
    ask = ready
    members = []
    for number, m in enumerate(container.memberships().members_of(principal.org_id), 1):
        email = principal.email if m.user_id == principal.user_id else None
        if email is None and ask:
            try:
                with _OUTSIDE_SLOTS:
                    email = service.email_of(m.user_id)
            except SignInServiceError:
                logger.warning("team_emails_unavailable")
                ask = False
        managed = m.role in RESETTABLE
        members.append(
            TeamMember(
                user_id=m.user_id,
                user_number=number,
                email=email,
                role=m.role,
                can_reset=managed and m.active and ready,
                active=m.active,
                can_switch=managed,
            )
        )
    return TeamResponse(members=members, can_add=ready)


@router.post(
    "/team",
    status_code=201,
    response_model=GeneratedPasswordResponse,
    responses={
        **_AUTH,
        400: {
            "model": Problem,
            "description": "The current password is wrong (`wrong_password`), or that is not an "
            "email address (`invalid_address`)",
        },
        409: {
            "model": Problem,
            "description": "That email has an account (`email_exists`), the server has no "
            "Supabase admin key (`team_key_missing`), Supabase refused the password "
            "(`password_refused`), or another sign-in provider is used",
        },
        429: _THROTTLED,
        503: _UNAVAILABLE,
    },
    summary="Add a team member (owner)",
)
def add_member(
    body: MemberAddRequest,
    request: Request,
    principal: OwnerDep,
    container: ContainerDep,
) -> GeneratedPasswordResponse | JSONResponse:
    provider = _local(container)
    if not _EMAIL.fullmatch(body.email):
        raise EmailRefusedError("not an email address")
    if provider is None:
        service = container.password_service()
        if service is None:
            return _unsupported()
        return _add_at_service(body, request, principal, container, service)
    refusal = _step_up(
        request,
        principal,
        provider,
        body.current_password,
        "member add refused for user %d: wrong password",
    )
    if refusal is not None:
        return refusal
    memberships = container.memberships()
    joined: list[str] = []

    def join(user_id: str) -> None:
        memberships.add(
            Membership(user_id, principal.org_id, principal.org_name, Role(body.role), True)
        )
        joined.append(user_id)

    new = passphrase.generate_password(body.kind)
    try:
        user_id = provider.add_account(body.email, new, before_saving=join, temporary=True)
    except AccountExistsError:
        return problem_response(409, "email_exists", "That email already has an account")
    except Exception:
        for user_id in joined:  # no account was saved: take the membership back
            memberships.remove(user_id, principal.org_id)
        raise
    note(container, TEAM_CHANGED, principal.user_id)
    logger.warning(
        "team member %d added as %s by %s",
        provider.user_number(user_id) or 0,
        body.role,
        _who(container, principal.user_id),
    )
    return GeneratedPasswordResponse(password=new, expires_at=None)


def _add_at_service(
    body: MemberAddRequest, request: Request, principal, container, service: PasswordService
) -> GeneratedPasswordResponse | JSONResponse:
    """Supabase sign-in: the account first, then the membership; if that fails, neither stays."""
    if not service.team_ready:
        raise TeamKeyMissingError("no admin key")
    refusal = _service_step_up(
        request, principal, container, service, body.current_password, "member add"
    )
    if refusal is not None:
        return refusal
    memberships = container.memberships()
    new = passphrase.generate_password(body.kind)
    with _OUTSIDE_SLOTS:
        user_id = service.create_account(body.email.strip().lower(), new)
        try:
            memberships.add(
                Membership(
                    user_id,
                    principal.org_id,
                    principal.org_name,
                    Role(body.role),
                    must_change_password=True,
                )
            )
        except Exception:
            for undo, args in (
                (memberships.remove, (user_id, principal.org_id)),
                (service.delete_account, (user_id,)),
            ):
                try:
                    undo(*args)
                except Exception as exc:  # noqa: BLE001 - the first error is the one to answer
                    logger.error("member_add_not_undone (%s)", type(exc).__name__)
            raise
    note(container, TEAM_CHANGED, principal.user_id)
    logger.warning(
        "team member %s added as %s by %s",
        _who(container, user_id),
        body.role,
        _who(container, principal.user_id),
    )
    return GeneratedPasswordResponse(password=new, expires_at=None)


_SWITCH_RESPONSES: dict[int | str, dict] = {
    **_AUTH,
    400: _WRONG_PASSWORD,
    404: {"model": Problem, "description": "No such member of your organisation"},
    409: {
        "model": Problem,
        "description": "The owner and yourself are never switched (`not_switchable`), or "
        "another sign-in provider is used",
    },
    429: _THROTTLED,
    503: _UNAVAILABLE,
}


def _switch_member(
    user_id: str, active: bool, password: str, request: Request, principal, container
) -> Response:
    provider = _local(container)
    service = container.password_service() if provider is None else None
    if provider is None and service is None:
        return _unsupported()
    memberships = container.memberships()
    members = memberships.members_of(principal.org_id)
    member = next((m for m in members if m.user_id == user_id), None)
    if member is None or (provider is not None and provider.user_number(user_id) is None):
        return problem_response(404, "not_found", "No such member")  # another org's id (API1)
    if member.role not in RESETTABLE or user_id == principal.user_id:
        return problem_response(409, "not_switchable", "The owner cannot be switched off")
    if provider is None:
        refusal = _service_step_up(
            request, principal, container, service, password, "member switch"
        )
    else:
        refusal = _step_up(
            request,
            principal,
            provider,
            password,
            "member switch refused for user %d: wrong password",
        )
    if refusal is not None:
        return refusal
    # Fails closed both ways: the membership stops every request first when switching off, and is
    # restored last when switching on.
    if provider is None:  # Supabase sign-in: the membership is all there is to switch
        memberships.set_active(user_id, principal.org_id, active)
    elif active:
        provider.set_switched_off(user_id, False)
        memberships.set_active(user_id, principal.org_id, True)
    else:
        memberships.set_active(user_id, principal.org_id, False)
        provider.set_switched_off(user_id, True)
    note(container, TEAM_CHANGED, principal.user_id)
    logger.warning(
        "team member %s switched %s by %s",
        _who(container, user_id).removeprefix("user "),
        "on" if active else "off",
        _who(container, principal.user_id),
    )
    return Response(status_code=204)


@router.post(
    "/team/{user_id}/off",
    status_code=204,
    responses=_SWITCH_RESPONSES,
    summary="Switch a team member off (owner)",
)
def switch_member_off(
    user_id: str,
    body: MemberSwitchRequest,
    request: Request,
    principal: OwnerDep,
    container: ContainerDep,
) -> Response:
    return _switch_member(user_id, False, body.current_password, request, principal, container)


@router.post(
    "/team/{user_id}/on",
    status_code=204,
    responses=_SWITCH_RESPONSES,
    summary="Switch a team member on again (owner)",
)
def switch_member_on(
    user_id: str,
    body: MemberSwitchRequest,
    request: Request,
    principal: OwnerDep,
    container: ContainerDep,
) -> Response:
    return _switch_member(user_id, True, body.current_password, request, principal, container)


@router.post(
    "/team/{user_id}/password",
    response_model=GeneratedPasswordResponse,
    responses={
        **_AUTH,
        400: _WRONG_PASSWORD,
        404: {
            "model": Problem,
            "description": "No such member of your organisation (`not_found`), or their account "
            "was deleted at Supabase (`account_missing`)",
        },
        409: {
            "model": Problem,
            "description": "That member's password is not reset here (`not_resettable`), the "
            "server has no Supabase admin key (`team_key_missing`), Supabase refused the password "
            "(`password_refused`), or another sign-in provider is used",
        },
        429: _CHANGE_THROTTLED,
        503: _UNAVAILABLE,
    },
    summary="Reset a team member's password (owner)",
)
def reset_password(
    user_id: str,
    body: PasswordResetRequest,
    request: Request,
    principal: OwnerDep,
    container: ContainerDep,
) -> GeneratedPasswordResponse | JSONResponse:
    provider = _local(container)
    service = container.password_service() if provider is None else None
    if provider is None and service is None:
        return _unsupported()
    member = next(
        (m for m in container.memberships().members_of(principal.org_id) if m.user_id == user_id),
        None,
    )
    if member is None or (provider is not None and provider.user_number(user_id) is None):
        return problem_response(404, "not_found", "No such member")  # another org's id (API1)
    if member.role not in RESETTABLE:
        return problem_response(
            409, "not_resettable", "Change the owner's password under Your password"
        )
    if provider is None:
        return _reset_at_service(user_id, body, request, principal, container, service)
    refusal = _step_up(
        request,
        principal,
        provider,
        body.current_password,
        "password reset refused for user %d: wrong password",
    )
    if refusal is not None:
        return refusal
    new = passphrase.generate_password(body.kind)
    provider.reset_password(user_id, new)
    return GeneratedPasswordResponse(password=new, expires_at=None)


def _reset_at_service(
    user_id: str,
    body: PasswordResetRequest,
    request: Request,
    principal,
    container,
    service: PasswordService,
) -> GeneratedPasswordResponse | JSONResponse:
    """Supabase sign-in: signed out and gated first, then the new password. The gate goes back to
    what it was only when Supabase refused the password: with no answer it may have changed."""
    if not service.team_ready:
        raise TeamKeyMissingError("no admin key")
    refusal = _service_step_up(
        request, principal, container, service, body.current_password, "password reset"
    )
    if refusal is not None:
        return refusal
    memberships = container.memberships()
    new = passphrase.generate_password(body.kind)
    with _only_change(user_id) as free:
        if not free:
            return _busy()
        member = memberships.for_user(user_id)  # read again: they may just have changed it
        if member is None or member.org_id != principal.org_id:
            return problem_response(404, "not_found", "No such member")
        memberships.set_must_change(user_id, member.org_id, True)
        memberships.set_signed_in_after(user_id, member.org_id, service.now())
        try:
            with _OUTSIDE_SLOTS:
                service.set_password(user_id, new)
        except SignInServiceError:
            logger.error("password reset of %s got no clear answer", _who(container, user_id))
            raise
        except (PasswordRefusedError, AccountMissingError):  # no password was set
            memberships.set_must_change(user_id, member.org_id, member.must_change_password)
            raise
    note(container, TEAM_CHANGED, principal.user_id)
    logger.warning(
        "password of team member %s reset by %s",
        _who(container, user_id),
        _who(container, principal.user_id),
    )
    return GeneratedPasswordResponse(password=new, expires_at=None)


# ---- the encryption key (owner) ---------------------------------------------------------------


class KeyStatusResponse(BaseModel):
    source: Literal["file", "environment"] = Field(
        description="The key file the app made, or variables set in .env (never rotated here)"
    )
    version: int = Field(ge=1, description="The version new data is encrypted with")
    rotated_on: date | None = Field(description="The last rotation; null when none yet")
    due_on: date | None = Field(description="The next automatic rotation; null for .env")
    banner: (
        Literal["due_soon", "due_30", "due_7", "due_2", "overdue", "environment"] | None
    ) = Field(
        description="Desktop: due_soon from 14 days before due_on, overdue on and after it, or "
        "environment for a key set in .env. Hosted server ledger (Q199): due_30, due_7 and due_2 "
        "from 30, 7 and 2 days before due_on, overdue once due_on has passed, else null"
    )
    backup_exported_on: date | None = Field(description="The last key backup download")
    backup_due: bool = Field(
        description="True after a rotation until the next key backup download (Q149)"
    )
    backup_outdated: bool = Field(
        description="True when the last key backup was made for an earlier key, so it does not "
        "open the ledger as it is now",
    )
    hosted: bool | None = Field(
        default=None,
        description="True on a hosted server ledger (Q199): due_on is a year after rotated_on, "
        "kept in the ledger, and reminder emails apply. Absent on the desktop",
    )
    days_left: int | None = Field(
        default=None,
        description="Hosted only: whole days to due_on (0 on the day, negative once past)",
    )


class KeyRotatedResponse(BaseModel):
    version: int = Field(ge=2)
    rotated_on: date


class ReminderAddressesRequest(BaseModel):
    """The whole list, replacing the stored one (Q199). Addresses travel in the body only: a URL
    can reach a log line, a body does not."""

    model_config = ConfigDict(extra="forbid")

    addresses: list[str] = Field(
        max_length=50,
        description="At most 5 addresses once cleaned (lower case, no duplicates). An empty list "
        "turns the email reminders off",
    )


class ReminderConfirmRequest(BaseModel):
    """The code that one address was emailed (Q203). Both travel in the body, never in a URL."""

    model_config = ConfigDict(extra="forbid")

    recipient: str = Field(
        max_length=254, description="The reminder address that was emailed the code"
    )
    code: str = Field(max_length=16)


class ReminderResendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipient: str = Field(max_length=254, description="A reminder address that is waiting")


class ReminderAddressesResponse(BaseModel):
    addresses: list[str] = Field(
        description="Every address on the list, confirmed or waiting for its code"
    )
    waiting: list[str] = Field(
        default_factory=list,
        description="The addresses that have not confirmed yet. A reminder goes to a confirmed "
        "address only",
    )
    confirmation_mail: Literal["none", "sent", "failed", "not_configured"] = Field(
        default="none",
        description="What happened to the confirmation email(s) this call made: `none` (no new "
        "address), `sent`, `failed` or `not_configured` (no mail set up on the server). A waiting "
        "address can always be sent a new code",
    )
    code_valid_hours: int = Field(
        default=24, description="How long a confirmation code works after it was emailed"
    )
    max_addresses: int = Field(description="How many addresses the list may hold")
    available: bool = Field(
        description="False when this ledger is not a hosted server ledger: there is no list"
    )
    email_configured: bool = Field(
        description="False until the mail address and its app password are set on the server; "
        "no email goes before that, the banner still shows"
    )


class KeyBackupResponse(BaseModel):
    """Answered once: the web saves `file_text` as `filename` and shows `passphrase`."""

    filename: str
    passphrase: str = Field(description="6 words; not stored anywhere, shown once")
    file_text: str = Field(description="The encrypted backup file (JSON text)")


_KEY_REFUSALS = {
    "key_from_environment": (409, "Your key is set in .env: change it there"),
    "another_finhive_open": (409, "Close the desktop app first"),
    # Lane KEYROT (H-Q31): a hosted or server ledger is rotated by the owner's job, not here.
    # Lane KEY (Q212): the key's saved place did not give it, or did not take the new one.
    "key_not_there": (409, "The key is not at its saved place: plug in your key drive"),
    "key_not_saved": (503, "The new key could not be saved at its place, so nothing changed"),
    "server_ledger": (
        409,
        "This ledger is hosted: its key is rotated with the rotation job, not here. "
        "See docs/security/key-rotation.md, A hosted ledger",
    ),
    # Lane KEYDUE (Q199): the reminder list lives in the hosted ledger only.
    "not_hosted": (409, "Reminder emails are for a hosted ledger only"),
    "backup_failed": (503, "The ledger could not be backed up, so the key was not rotated"),
    # Review N2: the key file moved to the new key, the rows did not; a restart finishes it.
    "reencrypt_pending": (
        503,
        "The new key is in place; restart FinHive to finish moving the ledger to it.",
    ),
}
_ENV_ONLY = {409: {"model": Problem, "description": "The key is set in .env"}}


def _key_refused(code: str) -> JSONResponse:
    status, detail = _KEY_REFUSALS[code]
    return problem_response(status, code, detail)


@router.get(
    "/key",
    response_model=KeyStatusResponse,
    response_model_exclude_unset=True,
    responses=_AUTH,
    summary="The encryption key (owner)",
)
def read_key(principal: OwnerDep, container: ContainerDep) -> KeyStatusResponse:
    s = container.key_status()
    # `hosted` and `days_left` are set only for a hosted server ledger (Q199), so the desktop's
    # answer is the same bytes as before.
    hosted = {"hosted": True, "days_left": s.days_left} if s.hosted else {}
    return KeyStatusResponse(
        source=s.source,
        version=s.version,
        rotated_on=s.rotated_on,
        due_on=s.due_on,
        banner=s.banner,
        backup_exported_on=s.backup_exported_on,
        backup_due=s.backup_due,
        backup_outdated=s.backup_outdated,
        **hosted,
    )


@router.post(
    "/key/rotate",
    response_model=KeyRotatedResponse,
    responses={
        **_AUTH,
        409: {
            "model": Problem,
            "description": "The key is set in .env, or another FinHive process is open",
        },
        503: {
            "model": Problem,
            "description": "The backup failed or the ledger is busy (nothing changed), or the "
            "new key is in place and a restart finishes moving the ledger (`reencrypt_pending`)",
        },
    },
    summary="Rotate the encryption key now (owner)",
)
def rotate_key(principal: OwnerDep, container: ContainerDep) -> KeyRotatedResponse | JSONResponse:
    from finhive_app.infrastructure.alembic_migrations import LedgerUpgradeBusyError
    from finhive_app.infrastructure.security.key_rotation import RotationRefused

    try:
        version = container.rotate_key()
    except RotationRefused as refused:
        return _key_refused(refused.code)
    except LedgerUpgradeBusyError:
        return ledger_busy_problem()
    except Exception as exc:  # noqa: BLE001 - a fixed answer; the type only goes to the log
        logger.error("key_rotation_failed (%s)", type(exc).__name__)
        return problem_response(500, "rotation_failed", "The key was not rotated")
    note(container, KEY_REPLACED, principal.user_id)
    return KeyRotatedResponse(version=version, rotated_on=container.clock.today())


def _reminders(container, mail: str = "none") -> ReminderAddressesResponse:
    from finhive_app.infrastructure.security.hosted_key_state import (
        CONFIRM_VALID_HOURS,
        MAX_ADDRESSES,
    )

    available = container.key_reminders_available()
    return ReminderAddressesResponse(
        addresses=container.key_reminder_addresses() if available else [],
        waiting=container.key_reminder_waiting() if available else [],
        confirmation_mail=mail,
        code_valid_hours=CONFIRM_VALID_HOURS,
        max_addresses=MAX_ADDRESSES,
        available=available,
        email_configured=container.key_reminder_email_configured(),
    )


@router.get(
    "/key/reminders",
    response_model=ReminderAddressesResponse,
    responses=_AUTH,
    summary="The addresses that get the key rotation reminders (owner)",
)
def read_key_reminders(principal: OwnerDep, container: ContainerDep) -> ReminderAddressesResponse:
    return _reminders(container)


@router.put(
    "/key/reminders",
    response_model=ReminderAddressesResponse,
    responses={
        **_AUTH,
        400: {
            "model": Problem,
            "description": "An address is not valid (`invalid_address`) or there are more than 5 "
            "(`too_many_addresses`); the list is unchanged",
        },
        409: {"model": Problem, "description": "Not a hosted ledger (`not_hosted`)"},
    },
    summary="Replace the addresses that get the key rotation reminders (owner)",
    description="Each NEW address is saved as waiting and gets one email with a confirmation "
    "code; it gets no reminder until the code is entered (`POST .../confirm`). An address "
    "already on the list keeps its state.",
)
def write_key_reminders(
    body: ReminderAddressesRequest,
    principal: OwnerDep,
    container: ContainerDep,
) -> ReminderAddressesResponse | JSONResponse:
    from finhive_app.infrastructure.security.hosted_key_state import InvalidAddressesError
    from finhive_app.infrastructure.security.key_rotation import RotationRefused

    try:
        stored, mail = container.set_key_reminder_addresses(body.addresses)
    except InvalidAddressesError as refused:
        # Fixed words; never the address (rule 9). The list stays as it was.
        if refused.code == "too_many":
            return problem_response(
                400, "too_many_addresses", "At most 5 addresses can get the reminders"
            )
        return problem_response(400, "invalid_address", "An address is not valid")
    except RotationRefused as refused:
        return _key_refused(refused.code)
    # The audit line: who changed the list and how long it is now, never an address.
    logger.warning(
        "key reminder addresses changed by %s (%d addresses)",
        _who(container, principal.user_id),
        len(stored),
    )
    return _reminders(container, mail)


@router.post(
    "/key/reminders/confirm",
    response_model=ReminderAddressesResponse,
    responses={
        **_AUTH,
        400: {
            "model": Problem,
            "description": "The code is wrong, expired (24 hours), used up (5 wrong tries) or "
            "the address is not waiting (`confirmation_failed`); ask for a new code",
        },
        409: {"model": Problem, "description": "Not a hosted ledger (`not_hosted`)"},
    },
    summary="Confirm a reminder address with the code it was emailed (owner)",
)
def confirm_key_reminder(
    body: ReminderConfirmRequest, principal: OwnerDep, container: ContainerDep
) -> ReminderAddressesResponse | JSONResponse:
    from finhive_app.infrastructure.security.key_rotation import RotationRefused

    try:
        done = container.confirm_key_reminder(body.recipient, body.code)
    except RotationRefused as refused:
        return _key_refused(refused.code)
    if not done:  # one fixed answer for every reason (and never the address or the code)
        return problem_response(
            400, "confirmation_failed", "That code is wrong or has expired. Send a new one"
        )
    logger.warning("key reminder address confirmed by %s", _who(container, principal.user_id))
    return _reminders(container)


@router.post(
    "/key/reminders/resend",
    response_model=ReminderAddressesResponse,
    responses={
        **_AUTH,
        404: {"model": Problem, "description": "The address is not on the list (`not_on_list`)"},
        409: {
            "model": Problem,
            "description": "Not a hosted ledger (`not_hosted`), the address is already "
            "confirmed (`already_confirmed`) or no mail is set up on the server "
            "(`email_not_configured`)",
        },
        429: {"model": Problem, "description": "One new code a minute per address (`too_soon`)"},
        502: {"model": Problem, "description": "The mail server refused it (`mail_failed`)"},
    },
    summary="Email a waiting address a new confirmation code (owner)",
)
def resend_key_reminder_confirmation(
    body: ReminderResendRequest, principal: OwnerDep, container: ContainerDep
) -> ReminderAddressesResponse | JSONResponse:
    from finhive_app.infrastructure.security.key_rotation import RotationRefused

    try:
        outcome = container.resend_key_reminder_confirmation(body.recipient)
    except RotationRefused as refused:
        return _key_refused(refused.code)
    if outcome == "unknown":
        return problem_response(404, "not_on_list", "That address is not on the list")
    if outcome == "confirmed":
        return problem_response(409, "already_confirmed", "That address is already confirmed")
    if outcome == "not_configured":
        return problem_response(
            409, "email_not_configured", "Email is not set up on the server yet"
        )
    if outcome == "too_soon":
        return problem_response(429, "too_soon", "Wait a minute before asking for another code")
    if outcome != "sent":
        return problem_response(502, "mail_failed", "The email could not be sent. Try again")
    logger.warning("key reminder confirmation resent by %s", _who(container, principal.user_id))
    return _reminders(container, "sent")


@router.post(
    "/key/backup",
    response_model=KeyBackupResponse,
    responses={**_AUTH, 400: _WRONG_PASSWORD, **_ENV_ONLY, 429: _THROTTLED},
    summary="Download an encrypted backup of the key (owner)",
)
def export_key_backup(
    body: KeyBackupRequest, request: Request, principal: OwnerDep, container: ContainerDep
) -> KeyBackupResponse | JSONResponse:
    from finhive_app.infrastructure.security.key_rotation import RotationRefused

    provider = _local(container)
    if provider is None:
        return _unsupported()
    refusal = _step_up(
        request,
        principal,
        provider,
        body.current_password,
        "key backup refused for user %d: wrong password",
    )
    if refusal is not None:
        return refusal
    try:
        filename, words, text = container.export_key_backup(principal.user_id)
    except RotationRefused as refused:
        return _key_refused(refused.code)
    note(container, KEY_BACKUP, principal.user_id)
    logger.warning("key backup exported by user %d", provider.user_number(principal.user_id) or 0)
    return KeyBackupResponse(filename=filename, passphrase=words, file_text=text)


@router.post(
    "/key/backup/saved",
    status_code=204,
    responses={**_AUTH, **_ENV_ONLY},
    summary="I wrote down the key backup's passphrase (owner)",
)
def confirm_key_backup_saved(principal: OwnerDep, container: ContainerDep) -> Response:
    from finhive_app.infrastructure.security.key_rotation import RotationRefused

    try:
        container.confirm_key_backup_saved()
    except RotationRefused as refused:
        return _key_refused(refused.code)
    return Response(status_code=204)


__all__ = ["router"]
