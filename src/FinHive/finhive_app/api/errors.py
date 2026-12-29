"""Error bodies: every error is `application/problem+json` with a stable `code` (rule 11).

Nothing here echoes the request. A 422 names the field location and pydantic's error type,
never the rejected value; a 404, 405 or any `HTTPException` gets a fixed title, never the
exception's own `detail`; a 500 carries the exception TYPE name only (rule 13).
"""

from __future__ import annotations

import re
from typing import Any, get_args

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError, StarletteHTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from finhive_app.api.models.common import FieldProblem, Problem
from finhive_app.application.errors import LedgerBusyError, SecurityMovedError, StaleVersionError
from finhive_app.application.interfaces.identity import (
    AccountMissingError,
    EmailRefusedError,
    EmailTakenError,
    ForbiddenError,
    IdentityError,
    InvalidCredentialsError,
    InvalidTokenError,
    NoMembershipError,
    PasswordChangeRequiredError,
    PasswordRefusedError,
    SignInServiceError,
    TeamKeyMissingError,
    TokenExpiredError,
)
from finhive_app.infrastructure.database.session import is_lock_timeout

_IDENTITY_ERRORS: dict[type[IdentityError], tuple[int, str, str]] = {
    InvalidCredentialsError: (401, "invalid_credentials", "Email or password is wrong"),
    TokenExpiredError: (401, "token_expired", "Session expired"),
    InvalidTokenError: (401, "invalid_token", "Not signed in"),
    NoMembershipError: (403, "no_membership", "No access to this organisation"),
    ForbiddenError: (403, "forbidden", "Your role cannot do this"),
    PasswordChangeRequiredError: (403, "password_change_required", "Choose a new password first"),
    SignInServiceError: (503, "signin_unavailable", "The sign-in service did not answer"),
    PasswordRefusedError: (409, "password_refused", "The sign-in service refused that password"),
    EmailTakenError: (409, "email_exists", "That email already has an account"),
    EmailRefusedError: (400, "invalid_address", "That is not a valid email address"),
    AccountMissingError: (404, "account_missing", "Their sign-in account no longer exists"),
    TeamKeyMissingError: (409, "team_key_missing", "The server has no key to manage accounts"),
}

# The framework raises HTTPException for a route it cannot find (404) or a method it does not
# allow (405). Whatever `detail` it carries is dropped: the code and title are fixed here.
_HTTP_ERRORS: dict[int, tuple[str, str]] = {
    400: ("bad_request", "Bad request"),
    401: ("invalid_token", "Not signed in"),
    403: ("forbidden", "Your role cannot do this"),
    404: ("not_found", "Not found"),
    405: ("method_not_allowed", "Method not allowed"),
    409: ("conflict", "Conflict"),
    413: ("payload_too_large", "Request too large"),
    415: ("unsupported_media_type", "Unsupported media type"),
    422: ("validation_failed", "The request is not valid"),
    428: ("if_match_required", "If-Match header required"),
    429: ("rate_limited", "Too many requests"),
}

MAX_FIELD_PROBLEMS = 20
# A location part is a field name the route declared. Anything else (a free-form key, an
# unknown field the client invented) is replaced, so the body cannot echo client text.
_SAFE_LOC_PART = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]{0,63}$")
_UNKNOWN_FIELD_ERRORS = {"extra_forbidden"}
_LOC_KINDS = ("body", "query", "path", "header", "cookie")


def problem_response(
    status: int,
    code: str,
    title: str,
    detail: str | None = None,
    *,
    errors: list[FieldProblem] | None = None,
    current_version: int | None = None,
    security_version: int | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = Problem(
        title=title,
        status=status,
        code=code,
        detail=detail,
        errors=errors,
        current_version=current_version,
        security_version=security_version,
    )
    content = body.model_dump()
    for optional in ("errors", "current_version", "security_version"):
        if content.get(optional) is None:
            content.pop(optional, None)
    return JSONResponse(
        status_code=status,
        content=content,
        media_type="application/problem+json",
        headers=headers,
    )


def unhandled_problem(exc: BaseException) -> JSONResponse:
    # Type name only: str(exc) can carry names or amounts (FinHive data rule).
    return problem_response(500, "internal_error", "Something went wrong", type(exc).__name__)


def _stale_version_handler(_request: Request, exc: Exception) -> JSONResponse:
    """409 `edit_conflict` (KCH-121, Q43): the row changed after the client read it. The body
    carries the CURRENT version and nothing else about the row (rule 9); the client reloads."""
    assert isinstance(exc, StaleVersionError)
    return problem_response(
        409,
        "edit_conflict",
        "This record changed since you read it",
        current_version=exc.current_version,
    )


def _security_moved_handler(_request: Request, exc: Exception) -> JSONResponse:
    """409 `edit_conflict` for an Ask FinHive edit whose security moved on (C3 N8): `current_version`
    is the REPORT's (what `If-Match` names), `security_version` is the security's. Numbers only."""
    assert isinstance(exc, SecurityMovedError)
    return problem_response(
        409,
        "edit_conflict",
        "The security changed after this proposal was drafted",
        current_version=exc.current_version,
        security_version=exc.security_version,
    )


BUSY_RETRY_AFTER_SECONDS = "5"


def ledger_busy_problem() -> JSONResponse:
    """503 `ledger_busy` (S5): another writer holds the ledger's write lock. Nothing was
    written, so the client may send the same request again after `Retry-After` seconds."""
    return problem_response(
        503,
        "ledger_busy",
        "The ledger is busy. Try again in a moment",
        headers={"Retry-After": BUSY_RETRY_AFTER_SECONDS},
    )


def _ledger_busy_handler(_request: Request, _exc: Exception) -> JSONResponse:
    return ledger_busy_problem()


def _database_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    """SQLite's "database is locked" from a write that is not behind `lock_for_write` (a
    sign-in's token write, say) is the same busy ledger: 503. Any other database error is not
    ours to answer: it goes on to the platform middleware, which logs its type and answers 500.
    (A write behind `lock_for_write` raises `LedgerBusyError`, handled above.)"""
    if is_lock_timeout(exc):
        return ledger_busy_problem()
    raise exc


def _identity_handler(_request: Request, exc: Exception) -> JSONResponse:
    for error_type in type(exc).__mro__:
        if error_type in _IDENTITY_ERRORS:
            status, code, title = _IDENTITY_ERRORS[error_type]
            return problem_response(status, code, title)
    return problem_response(401, "invalid_token", "Not signed in")


def _http_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code, title = _HTTP_ERRORS.get(exc.status_code, ("http_error", "Request refused"))
    headers = {k: v for k, v in (exc.headers or {}).items() if k.lower() == "allow"}
    return problem_response(exc.status_code, code, title, headers=headers or None)


def _model_names(annotation: Any, seen: set[Any], names: set[str]) -> None:
    """Field names and aliases of every pydantic model reachable from `annotation`."""
    if annotation in seen:
        return
    seen.add(annotation)
    fields = getattr(annotation, "model_fields", None)
    if isinstance(fields, dict):
        for name, field in fields.items():
            names.add(name)
            for alias in (field.alias, field.validation_alias):
                if isinstance(alias, str):
                    names.add(alias)
            _model_names(field.annotation, seen, names)
    for arg in get_args(annotation):
        _model_names(arg, seen, names)


def _dependant_names(dependant: Any, seen: set[Any], names: set[str]) -> None:
    for group in ("path_params", "query_params", "header_params", "cookie_params", "body_params"):
        for field in getattr(dependant, group, ()):
            names.add(field.name)
            alias = getattr(field, "alias", None)
            if isinstance(alias, str):
                names.add(alias)
            annotation = getattr(getattr(field, "field_info", None), "annotation", None)
            _model_names(annotation, seen, names)
    for sub in getattr(dependant, "dependencies", ()):
        _dependant_names(sub, seen, names)


def declared_names(route: Any) -> frozenset[str]:
    """Every parameter and body-field name the matched route declares. A string in a 422
    `loc` that is not one of these (a key of a free-form dict, a field the client made up)
    is client text and is never echoed."""
    names: set[str] = set(_LOC_KINDS)
    if route is None:
        return frozenset(names)
    _dependant_names(route.dependant, set(), names)
    return frozenset(names)


def _safe_loc(error: dict[str, Any], allowed: frozenset[str]) -> list[str | int]:
    parts: list[str | int] = []
    for part in error.get("loc", ()):
        if isinstance(part, int) or (
            isinstance(part, str) and part in allowed and _SAFE_LOC_PART.match(part)
        ):
            parts.append(part)
        else:
            parts.append("*")
    if parts and error.get("type") in _UNKNOWN_FIELD_ERRORS:
        parts[-1] = "*"
    return parts


def _validation_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    allowed = declared_names(request.scope.get("route"))
    fields = [
        FieldProblem(loc=_safe_loc(error, allowed), code=str(error.get("type", "invalid")))
        for error in exc.errors()[:MAX_FIELD_PROBLEMS]
    ]
    code, title = _HTTP_ERRORS[422]
    return problem_response(422, code, title, errors=fields)


async def _unhandled_handler(_request: Request, exc: Exception) -> JSONResponse:
    return unhandled_problem(exc)


class InvalidCursorError(ValueError):
    """A paging cursor that is malformed, tampered with, or made for another list.
    Raised by `paging.CursorCodec.decode`; the handler below maps it to 400."""


def _cursor_handler(_request: Request, _exc: Exception) -> JSONResponse:
    return problem_response(400, "invalid_cursor", "The paging cursor is not valid")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(IdentityError, _identity_handler)
    app.add_exception_handler(InvalidCursorError, _cursor_handler)
    app.add_exception_handler(StaleVersionError, _stale_version_handler)
    app.add_exception_handler(SecurityMovedError, _security_moved_handler)
    app.add_exception_handler(LedgerBusyError, _ledger_busy_handler)
    app.add_exception_handler(OperationalError, _database_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    # Backstop for a failure the platform middleware cannot answer (a response already
    # started). Starlette runs it outside every middleware, so it adds no headers.
    app.add_exception_handler(Exception, _unhandled_handler)
