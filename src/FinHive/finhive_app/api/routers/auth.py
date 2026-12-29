"""POST /api/auth/token, /api/auth/refresh, /api/auth/sign-out (wave 4, lane W-S; Q85), and
GET/POST /api/auth/setup (Q208).

The web app signs in here. These are the only routes besides health that need no bearer token:
they are how a person gets one.

What each route promises (OWASP API2):

- `token`: a wrong email and a wrong password get the same 401 body (the provider runs one
  argon2 verify against a dummy hash for an unknown email). Failures are counted per client and
  per account (`SignInThrottle`); a full counter is 429 with `Retry-After`, the same for an
  account that exists and one that does not, and it is answered before the account is looked up.
- `refresh`: a refresh token works once. A used, unknown, expired or signed-out one is 401.
  With an outside sign-in service, one address's refused refreshes are limited (429) before they
  reach it.
- Both: when the outside service does not answer (503 `signin_unavailable`) nothing is counted
  and the cookie stays.
- `sign-out`: always 204. It ends the session if the token names one, and says nothing about
  whether it did.

- `setup`: the first owner, made in the browser. GET says whether the screen is needed. POST makes
  the owner once, only on the local (not hosted) service, only for a caller on this PC that names
  it by a loopback name with no forwarding header, and never when an account exists. It needs the
  session header (a cross-site form cannot set it) and refuses another origin.

No email, password or token is logged here, echoed in a body or put in a metric: the platform
middleware keys metrics by the route template, and an error body never repeats the request.
Each route is a body route, so the platform's body cap and rate limit apply (`middleware.py`,
`ROUTE_BODY_CAPS`).

Cookie mode (wave 4b, lane 4b-1; Q96). The web page keeps the access token in memory and the
refresh token in a cookie it cannot read. A request asks for it with the header
`X-FinHive-Session: cookie`; without that header every route behaves exactly as above (body mode).
In cookie mode:

- `token` and `refresh` put the refresh token in the cookie `finhive_refresh` (HttpOnly,
  SameSite=Strict, Path=/api/auth, Max-Age = the refresh token's lifetime, Secure on https) and
  leave `refresh_token` out of the body;
- `refresh` reads the cookie (it takes no body), rotates it, and answers 401 plus a cleared
  cookie for a missing, unknown, used or expired one;
- `sign-out` revokes the cookie's token and clears the cookie; it is 204 whatever the cookie held.

The cross-site guards, in order: SameSite=Strict (the browser does not send the cookie from
another site); the custom header, which a cross-site form cannot set and a cross-origin `fetch`
can set only after a CORS preflight this API never grants; and an `Origin` check: a cookie-mode
request whose `Origin` is not this server's own origin is 403. The cookie is read ONLY when the
header is present, so a request without it can never act on the cookie. No cookie value is ever
logged or put in a body.
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from typing import Annotated

from fastapi import APIRouter, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from finhive_app import config
from finhive_app.api.deps import ContainerDep
from finhive_app.api.errors import problem_response
from finhive_app.api.host_guard import LOOPBACK_NAMES
from finhive_app.api.models.common import Problem
from finhive_app.application.interfaces.identity import (
    InvalidCredentialsError,
    InvalidTokenError,
    SessionTokens,
)
from finhive_app.infrastructure.auth.first_owner import (
    create_first_owner,
    is_unclaimed,
    nobody_can_sign_in,
)
from finhive_app.infrastructure.auth.local_provider import MIN_PASSWORD_LENGTH, REFRESH_TTL_S
from finhive_app.infrastructure.auth.throttle import SignInThrottle
from finhive_app.infrastructure.security.security_log import (
    SIGN_IN_BLOCKED,
    SIGN_IN_FAILED,
    SIGNED_IN,
    note,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# OWASP Top 10:2025 A09 (wave 4b, lane W-SEC): a refused sign-in and a lockout each write one
# WARNING line, the fixed event name and nothing else. Never an email, password, token, cookie
# value, user id or address: the tests feed real values and search the log for them.
logger = logging.getLogger(__name__)

MAX_EMAIL_CHARS = 254
MAX_PASSWORD_CHARS = 1024  # far above any real password; keeps a hostile one from costing time
MAX_TOKEN_CHARS = 512  # refresh tokens are 43 characters

SESSION_HEADER = "X-FinHive-Session"  # `cookie` asks for cookie mode
COOKIE_MODE = "cookie"
REFRESH_COOKIE = "finhive_refresh"
COOKIE_PATH = "/api/auth"  # the cookie goes to the three sign-in routes and nowhere else


class SignInRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=1, max_length=MAX_EMAIL_CHARS)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_CHARS)


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1, max_length=MAX_TOKEN_CHARS)


class SignOutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1, max_length=MAX_TOKEN_CHARS)


class SetupStatusResponse(BaseModel):
    needed: bool = Field(description="True when this PC may make the first owner account now")
    no_sign_in: bool = Field(
        default=False,
        description="True when no one can sign in and no owner can be made here: the account "
        "command is the way in",
    )
    demo: bool = Field(
        default=False,
        description="The online demo with made-up data. With `no_sign_in`: the open ledger is a "
        "demo kept outside the data folder",
    )


class FirstOwnerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=MAX_EMAIL_CHARS, pattern=r"^\s*[^@\s]+@[^@\s]+\s*$")
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_CHARS)


class CookieTokenResponse(BaseModel):
    """Cookie mode: the refresh token is in the cookie, never in the body."""

    access_token: str
    expires_in: int = Field(ge=0, description="Seconds until the access token expires")
    token_type: str = "bearer"  # noqa: S105 - the OAuth token type, a label

    @classmethod
    def from_tokens(cls, tokens: SessionTokens) -> CookieTokenResponse:
        return cls(
            access_token=tokens.access_token,
            expires_in=max(0, tokens.expires_at - int(time.time())),
        )


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    expires_in: int = Field(ge=0, description="Seconds until the access token expires")
    token_type: str = "bearer"  # noqa: S105 - the OAuth token type, a label

    @classmethod
    def from_tokens(cls, tokens: SessionTokens) -> TokenResponse:
        return cls(
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            expires_in=max(0, tokens.expires_at - int(time.time())),
        )


# Descriptions are ours, never `http.HTTPStatus` phrases (see app.py).
_CROSS_SITE = {
    "model": Problem,
    "description": (
        "Cookie mode: the request names another origin (`cross_site_refused`). "
        "Nothing is used up and no cookie is set"
    ),
}
_SET_COOKIE = {
    "Set-Cookie": {
        "description": (
            "Cookie mode only: `finhive_refresh` (HttpOnly, SameSite=Strict, Path=/api/auth, "
            "Max-Age as long as the refresh token; Secure on https). A refusal clears it"
        ),
        "schema": {"type": "string"},
    }
}
_NO_ANSWER = {
    "model": Problem,
    "description": "The outside sign-in service did not answer (`signin_unavailable`)",
}
_SIGN_IN_ERRORS: dict[int | str, dict] = {
    401: {"model": Problem, "description": "Email or password is wrong"},
    403: _CROSS_SITE,
    200: {"description": "Signed in", "headers": _SET_COOKIE},
    429: {
        "model": Problem,
        "description": "Too many sign-in attempts; wait for `Retry-After` seconds",
        "headers": {
            "Retry-After": {"description": "Seconds to wait", "schema": {"type": "integer"}}
        },
    },
    503: _NO_ANSWER,
}
_REFRESH_ERRORS: dict[int | str, dict] = {
    401: {
        "model": Problem,
        "description": (
            "The refresh token is unknown, used or expired "
            "(cookie mode: and the cookie is cleared)"
        ),
        "headers": _SET_COOKIE,
    },
    403: _CROSS_SITE,
    200: {"description": "Tokens refreshed", "headers": _SET_COOKIE},
    429: {
        "model": Problem,
        "description": "Outside sign-in service only: too many refused refreshes from this address",
    },
    503: _NO_ANSWER,
}

_throttle_lock = threading.Lock()

SessionMode = Annotated[
    str | None,
    Header(
        alias=SESSION_HEADER,
        description="`cookie` keeps the refresh token in an HttpOnly cookie (the web app)",
    ),
]


def wants_cookie(mode: str | None) -> bool:
    return mode is not None and mode.strip().lower() == COOKIE_MODE


def _cross_site(request: Request) -> JSONResponse | None:
    """403 for a cookie-mode request that names another origin. A request with no `Origin` (a
    program, not a browser page) passes: a page cannot leave it out of a request it makes."""
    origin = request.headers.get("origin")
    if origin is None:
        return None
    # Hosted mode behind the Pages Function: the browser's origin is the public one, not this host.
    own = config.public_origin() or f"{request.url.scheme}://{request.headers.get('host', '')}"
    if origin.strip().lower() != own.lower():
        return problem_response(403, "cross_site_refused", "Cross-site request refused")
    return None


def _secure_cookie(request: Request) -> bool:
    return request.url.scheme == "https" or config.public_origin() is not None


def _set_refresh_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        token,
        max_age=REFRESH_TTL_S,
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
        # http://127.0.0.1 cannot carry a Secure cookie; behind the Function the API sees http
        # while the browser is on https, so the public origin decides there.
        secure=_secure_cookie(request),
    )


def _clear_refresh_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=_secure_cookie(request),
    )


def _body_missing() -> RequestValidationError:
    """The 422 FastAPI gives a required body that is not there (body mode is unchanged)."""
    return RequestValidationError([{"type": "missing", "loc": ("body",), "input": None}])


def _not_signed_in(request: Request) -> JSONResponse:
    refusal = problem_response(401, "invalid_token", "Not signed in")
    _clear_refresh_cookie(refusal, request)
    return refusal


def sign_in_throttle(request: Request) -> SignInThrottle:
    """The app's one throttle, built on first use and kept on `app.state` (a test may put its
    own there first)."""
    throttle = getattr(request.app.state, "sign_in_throttle", None)
    if throttle is None:
        with _throttle_lock:
            throttle = getattr(request.app.state, "sign_in_throttle", None)
            if throttle is None:
                # Hosted mode counts a lock-out per account AND client address (democloud S2).
                throttle = request.app.state.sign_in_throttle = SignInThrottle(
                    per_client_accounts=config.hosted_mode()
                )
    return throttle


def _client_of(request: Request) -> str:
    return request.client.host if request.client else ""


def throttle_client(request: Request) -> str:
    """The client the sign-in throttle counts: the peer address, and in hosted mode an IPv6
    client's /64 (one host owns a whole /64, so a /128 key would let it rotate addresses and
    never be locked out). The same key the rate limiter uses (C2 review S6)."""
    from finhive_app.api.middleware import bucket_key

    return bucket_key(_client_of(request), hosted=config.hosted_mode())


# At most this many password checks at once. Each argon2 verify holds 64 MiB, and an
# unauthenticated caller must not be able to start dozens of them together (review S2).
MAX_CONCURRENT_VERIFIES = 2
_VERIFY_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_VERIFIES)
# Checks at an OUTSIDE sign-in service hold no memory here, they only wait. They have their own,
# larger limit: with two slots, two calls to a stalled service would stop every sign-in (Q230).
_OUTSIDE_SLOTS = threading.BoundedSemaphore(8)
BUSY_RETRY_AFTER_S = 1


def _too_many(wait: int) -> JSONResponse:
    """The one 429 for a locked-out attempt and for a full set of slots: the same body for
    every account, so neither says whether the account exists."""
    return problem_response(
        429,
        "rate_limited",
        "Too many sign-in attempts. Try again later",
        headers={"Retry-After": str(wait)},
    )


# Refused refreshes at an OUTSIDE sign-in service, per client address (Q230, rule 12): all of them
# reach it from this server's one address, so one caller could use up its limit for everybody.
MAX_REFUSED_REFRESHES = 20
REFUSED_REFRESH_WINDOW_S = 5 * 60


def _outside_throttle(request: Request, name: str) -> SignInThrottle:
    with _throttle_lock:
        throttle = getattr(request.app.state, name, None)
        if throttle is None:
            throttle = SignInThrottle(
                max_failures=MAX_REFUSED_REFRESHES,
                window_seconds=REFUSED_REFRESH_WINDOW_S,
                per_client_accounts=True,  # no account is known here: only the address counts
            )
            setattr(request.app.state, name, throttle)
    return throttle


def _end_session(request: Request, container, token: str) -> None:
    """Sign out at the provider. It never says whether the token was good, so with an outside
    service every sign-out of an address counts (its own counter, not the refreshes'). Past the
    limit the service is not called: the browser's cookie goes, the session there runs out."""
    provider = container.identity_provider()
    if provider.name != "local":
        throttle = _outside_throttle(request, "sign_out_throttle")
        if throttle.begin(throttle_client(request), "")[1] is None:
            logger.warning("sign_out_not_sent")
            return
    provider.sign_out(token)


def _refresh(request: Request, container, token: str) -> SessionTokens | JSONResponse:
    """New tokens, or the 429. A refused refresh is counted; one that worked, or that got no
    verdict, is given back. The app's own sign-in is not counted: no outside limit to protect."""
    provider = container.identity_provider()
    if provider.name == "local":
        return provider.refresh(token)
    throttle, client = _outside_throttle(request, "refresh_throttle"), throttle_client(request)
    wait, stamp = throttle.begin(client, "")
    if stamp is None:
        logger.warning("refresh_locked_out")
        return _too_many(wait or BUSY_RETRY_AFTER_S)
    try:
        tokens = provider.refresh(token)
    except InvalidTokenError:
        raise  # the refusal was counted by `begin`
    except BaseException:
        throttle.abandon(client, "", stamp)
        raise
    throttle.abandon(client, "", stamp)  # not `succeed`: the address's refusals stay counted
    return tokens


# A request that carries one of these came through something that stands in front of the service.
# (and any `X-Forwarded-*`). A plain port forward adds no header and cannot be seen here.
_FORWARDING_HEADERS = ("forwarded", "via", "x-real-ip", "cf-connecting-ip", "true-client-ip")


def _from_this_pc(request: Request) -> bool:
    """True only for the local (not hosted) service, called from this PC by a loopback name."""
    forwarded = any(
        h in _FORWARDING_HEADERS or h.startswith("x-forwarded-") for h in request.headers
    )
    if config.hosted_mode() or forwarded:
        return False
    try:
        if not ipaddress.ip_address(_client_of(request)).is_loopback:
            return False
    except ValueError:
        return False
    host = request.headers.get("host", "").strip().lower()
    name, colon, port = host.rpartition(":")
    return (name if colon and port.isdigit() else host) in LOOPBACK_NAMES


@router.get(
    "/setup",
    response_model=SetupStatusResponse,
    response_model_exclude_defaults=True,
    summary="Is the first owner needed",
)
def read_setup(request: Request, container: ContainerDep) -> SetupStatusResponse:
    from finhive_app.api.demo_ephemeral import demo_ephemeral

    if demo_ephemeral():  # the page says on every screen that the data is made up
        return SetupStatusResponse(needed=False, demo=True)
    if not _from_this_pc(request):
        return SetupStatusResponse(needed=False)
    provider = container.identity_provider()
    if provider.name != "local":
        return SetupStatusResponse(needed=False)
    memberships = container.memberships()
    if is_unclaimed(provider, memberships):
        return SetupStatusResponse(needed=True)
    if not nobody_can_sign_in(provider, memberships):
        return SetupStatusResponse(needed=False)
    from finhive_app.infrastructure.auth.accounts_home import accounts_data_dir
    from finhive_app.infrastructure.database.session import DatabaseSession

    demo = accounts_data_dir(DatabaseSession.get_session) != config.DATA_DIR
    return SetupStatusResponse(needed=False, no_sign_in=True, demo=demo)


@router.post(
    "/setup",
    status_code=204,
    summary="Create the owner's account",
    responses={
        204: {"description": "The owner's account was made: sign in"},
        403: _CROSS_SITE,
        404: {"model": Problem, "description": "Not offered to this caller"},
        409: {
            "model": Problem,
            "description": "An account exists (`owner_exists`), or another sign-in provider "
            "is used (`unsupported_provider`)",
        },
    },
)
def create_owner(
    body: FirstOwnerRequest,
    request: Request,
    container: ContainerDep,
    session_mode: SessionMode = None,
) -> Response:
    if not _from_this_pc(request):
        return problem_response(404, "not_found", "Not found")
    if not wants_cookie(session_mode):  # only our own page sends the header
        return problem_response(403, "cross_site_refused", "Cross-site request refused")
    if (refusal := _cross_site(request)) is not None:
        return refusal
    provider = container.identity_provider()
    if provider.name != "local":
        return problem_response(
            409, "unsupported_provider", "Accounts are made in your sign-in provider"
        )
    if not create_first_owner(provider, container.memberships(), body.email, body.password):
        logger.warning("first_owner_refused")
        return problem_response(409, "owner_exists", "An account already exists. Sign in")
    logger.warning("first_owner_created")
    return Response(status_code=204)


def _known(provider, email: str) -> str | None:
    """Whose account an attempt was on, for the owner's record only (Q246). The same lookup for
    every attempt, and never in an answer. An outside sign-in service is not asked again."""
    find = getattr(provider, "user_id_for", None)
    return find(email) if find is not None else None


def _signed_in(provider, access_token: str) -> str | None:
    try:
        return provider.verify(access_token).user_id
    except Exception:  # noqa: BLE001 - the record must not stop a sign-in
        return None


@router.post(
    "/token",
    response_model=TokenResponse | CookieTokenResponse,
    responses=_SIGN_IN_ERRORS,
    summary="Sign in",
)
def sign_in(
    body: SignInRequest,
    request: Request,
    container: ContainerDep,
    session_mode: SessionMode = None,
) -> TokenResponse | JSONResponse:
    cookie = wants_cookie(session_mode)
    if cookie and (refusal := _cross_site(request)) is not None:
        return refusal
    throttle = sign_in_throttle(request)
    client = throttle_client(request)
    if (wait := throttle.pace(body.email, client)) is not None:
        # Hosted, past the account's ceiling: one attempt a second gets in, across all clients.
        # A 429 and no sleep: a sleeping route holds one of AnyIO's worker threads (C2 S6).
        return _too_many(wait)
    provider = container.identity_provider()
    slots = _VERIFY_SLOTS if provider.name == "local" else _OUTSIDE_SLOTS
    if not slots.acquire(blocking=False):
        return _too_many(BUSY_RETRY_AFTER_S)  # before anything is counted or looked up
    try:
        wait, stamp = throttle.begin(client, body.email)
        if stamp is None:
            logger.warning("sign_in_locked_out")
            note(container, SIGN_IN_BLOCKED, _known(provider, body.email))
            return _too_many(wait or BUSY_RETRY_AFTER_S)
        try:
            tokens = provider.sign_in(body.email, body.password)
        except InvalidCredentialsError:
            logger.warning("sign_in_refused")  # wrong password or unknown email: one wording
            note(container, SIGN_IN_FAILED, _known(provider, body.email))
            raise  # the failure was counted by `begin`
        except BaseException:
            throttle.abandon(client, body.email, stamp)
            raise
        throttle.succeed(client, body.email, stamp)
        note(container, SIGNED_IN, _signed_in(provider, tokens.access_token))
        if cookie:
            answer = JSONResponse(CookieTokenResponse.from_tokens(tokens).model_dump())
            _set_refresh_cookie(answer, request, tokens.refresh_token)
            return answer
        return TokenResponse.from_tokens(tokens)
    finally:
        slots.release()


@router.post(
    "/refresh",
    response_model=TokenResponse | CookieTokenResponse,
    responses=_REFRESH_ERRORS,
    summary="Refresh tokens",
)
def refresh(
    request: Request,
    container: ContainerDep,
    body: RefreshRequest | None = None,
    session_mode: SessionMode = None,
) -> TokenResponse | JSONResponse:
    """Body mode needs the body; cookie mode takes no body and reads the cookie."""
    if not wants_cookie(session_mode):
        if body is None:
            raise _body_missing()
        tokens = _refresh(request, container, body.refresh_token)
        return tokens if isinstance(tokens, JSONResponse) else TokenResponse.from_tokens(tokens)
    if (refusal := _cross_site(request)) is not None:
        return refusal
    token = request.cookies.get(REFRESH_COOKIE)
    if not token or len(token) > MAX_TOKEN_CHARS:
        return _not_signed_in(request)
    try:
        tokens = _refresh(request, container, token)
    except InvalidTokenError:
        return _not_signed_in(request)  # an unusable cookie is dropped, so it is not sent again
    if isinstance(tokens, JSONResponse):
        return tokens
    answer = JSONResponse(CookieTokenResponse.from_tokens(tokens).model_dump())
    _set_refresh_cookie(answer, request, tokens.refresh_token)
    return answer


@router.post(
    "/sign-out",
    status_code=204,
    summary="Sign out",
    responses={
        204: {
            "description": "Signed out (cookie mode: the cookie is cleared)",
            "headers": _SET_COOKIE,
        },
        403: _CROSS_SITE,
    },
)
def sign_out(
    request: Request,
    container: ContainerDep,
    body: SignOutRequest | None = None,
    session_mode: SessionMode = None,
) -> Response:
    if not wants_cookie(session_mode):
        if body is None:
            raise _body_missing()
        _end_session(request, container, body.refresh_token)
        return Response(status_code=204)
    if (refusal := _cross_site(request)) is not None:
        return refusal
    token = request.cookies.get(REFRESH_COOKIE)
    if token and len(token) <= MAX_TOKEN_CHARS:
        _end_session(request, container, token)
    answer = Response(status_code=204)
    _clear_refresh_cookie(answer, request)
    return answer


__all__ = ["router"]
