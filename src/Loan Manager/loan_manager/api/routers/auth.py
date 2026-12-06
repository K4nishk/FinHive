"""POST /api/auth/token, /api/auth/refresh and /api/auth/sign-out (wave 4, lane W-S; Q85).

The web grid signs in here; the desktop does not (Q85: it stays the local owner). These are the
only routes besides health that need no bearer token: they are how a person gets one.

What each route promises (OWASP API2):

- `token`: a wrong email and a wrong password get the same 401 body (the provider runs one
  argon2 verify against a dummy hash for an unknown email). Failures are counted per client and
  per account (`SignInThrottle`); a full counter is 429 with `Retry-After`, the same for an
  account that exists and one that does not, and it is answered before the account is looked up.
- `refresh`: a refresh token works once. A used, unknown, expired or signed-out one is 401.
- `sign-out`: always 204. It ends the session if the token names one, and says nothing about
  whether it did.

No email, password or token is logged here, echoed in a body or put in a metric: the platform
middleware keys metrics by the route template, and an error body never repeats the request.
Each route is a body route, so the platform's body cap and rate limit apply (`middleware.py`,
`ROUTE_BODY_CAPS`).
"""

from __future__ import annotations

import threading
import time

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from loan_manager.api.deps import ContainerDep
from loan_manager.api.errors import problem_response
from loan_manager.api.models.common import Problem
from loan_manager.application.interfaces.identity import InvalidCredentialsError, SessionTokens
from loan_manager.infrastructure.auth.throttle import SignInThrottle

router = APIRouter(prefix="/api/auth", tags=["auth"])

MAX_EMAIL_CHARS = 254
MAX_PASSWORD_CHARS = 1024  # far above any real password; keeps a hostile one from costing time
MAX_TOKEN_CHARS = 512  # refresh tokens are 43 characters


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
_SIGN_IN_ERRORS: dict[int | str, dict] = {
    401: {"model": Problem, "description": "Email or password is wrong"},
    429: {
        "model": Problem,
        "description": "Too many sign-in attempts; wait for `Retry-After` seconds",
        "headers": {
            "Retry-After": {"description": "Seconds to wait", "schema": {"type": "integer"}}
        },
    },
}
_REFRESH_ERRORS: dict[int | str, dict] = {
    401: {"model": Problem, "description": "The refresh token is unknown, used or expired"},
}

_throttle_lock = threading.Lock()


def sign_in_throttle(request: Request) -> SignInThrottle:
    """The app's one throttle, built on first use and kept on `app.state` (a test may put its
    own there first)."""
    throttle = getattr(request.app.state, "sign_in_throttle", None)
    if throttle is None:
        with _throttle_lock:
            throttle = getattr(request.app.state, "sign_in_throttle", None)
            if throttle is None:
                throttle = request.app.state.sign_in_throttle = SignInThrottle()
    return throttle


def _client_of(request: Request) -> str:
    return request.client.host if request.client else ""


# At most this many password checks at once. Each argon2 verify holds 64 MiB, and an
# unauthenticated caller must not be able to start dozens of them together (review S2).
MAX_CONCURRENT_VERIFIES = 2
_VERIFY_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_VERIFIES)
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


@router.post("/token", response_model=TokenResponse, responses=_SIGN_IN_ERRORS, summary="Sign in")
def sign_in(
    body: SignInRequest, request: Request, container: ContainerDep
) -> TokenResponse | JSONResponse:
    if not _VERIFY_SLOTS.acquire(blocking=False):
        return _too_many(BUSY_RETRY_AFTER_S)  # before anything is counted or looked up
    try:
        throttle = sign_in_throttle(request)
        client = _client_of(request)
        wait, stamp = throttle.begin(client, body.email)
        if stamp is None:
            return _too_many(wait or BUSY_RETRY_AFTER_S)
        try:
            tokens = container.identity_provider().sign_in(body.email, body.password)
        except InvalidCredentialsError:
            raise  # the failure was counted by `begin`
        except BaseException:
            throttle.abandon(client, body.email, stamp)
            raise
        throttle.succeed(client, body.email, stamp)
        return TokenResponse.from_tokens(tokens)
    finally:
        _VERIFY_SLOTS.release()


@router.post(
    "/refresh", response_model=TokenResponse, responses=_REFRESH_ERRORS, summary="Refresh tokens"
)
def refresh(body: RefreshRequest, container: ContainerDep) -> TokenResponse:
    return TokenResponse.from_tokens(container.identity_provider().refresh(body.refresh_token))


@router.post("/sign-out", status_code=204, summary="Sign out")
def sign_out(body: SignOutRequest, container: ContainerDep) -> Response:
    container.identity_provider().sign_out(body.refresh_token)
    return Response(status_code=204)


__all__ = ["router"]
