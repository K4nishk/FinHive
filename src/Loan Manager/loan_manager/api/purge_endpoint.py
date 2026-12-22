"""The purge endpoint for Cloud Scheduler (lane H-FIX1, H1 threat T6). Hosted mode only.

With scale to zero the hourly in-process purge (lane DEL) may never run: the container stops when
there is no traffic. Cloud Scheduler calls `POST /api/internal/purge` instead, with a Google OIDC
token. The call is accepted only when the token is signed by Google, unexpired, issued for this
service's URL (`FINHIVE_PURGE_AUDIENCE`) and carries the scheduler's service account address
(`FINHIVE_PURGE_CALLER`) as a verified email. Anything else is 401 (no usable token) or 403 (a
valid token for another caller). The route does not exist outside hosted mode (`create_app`).

The verifier sits on `app.state.oidc_verifier`, so a test can replace it; the real one fetches
Google's public keys with PyJWT and never logs a token or a claim.

The same daily call also runs the hosted key's rotation reminder check (lane KEYDUE, Q199): after
the purge, `Container.send_key_reminder` sends at most one reminder email for the stage the key
is in, once per stage per due date. It cannot fail the purge: its outcome is one fixed word in
the answer (`key_reminder`) and a failure is logged as a code only. The mail sender sits on
`app.state.key_reminder_sender` (None: Gmail from the environment, or nothing when no password
is set), so a test never sends mail.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

import jwt
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from loan_manager.api import lifecycle
from loan_manager.api.deps import ContainerDep
from loan_manager.api.errors import problem_response
from loan_manager.api.middleware import COUNT_UNVERIFIED

logger = logging.getLogger(__name__)

GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
PURGE_PATH = "/api/internal/purge"

Verifier = Callable[[str, str], Mapping[str, Any]]


class GoogleOidcVerifier:
    """Verifies a Google-signed OIDC token for one audience. Raises a `jwt.PyJWTError` when the
    signature, the expiry, the audience or the issuer is wrong, or a claim is missing.
    `key_for(token)` returns the signing key; the default asks Google's published keys, and a
    test hands in its own."""

    def __init__(self, key_for: Callable[[str], Any] | None = None) -> None:
        self._key_for = key_for or self._google_key
        self._jwks: jwt.PyJWKClient | None = None

    def _google_key(self, token: str) -> Any:
        if self._jwks is None:
            self._jwks = jwt.PyJWKClient(GOOGLE_CERTS_URL, timeout=5)
        return self._jwks.get_signing_key_from_jwt(token).key

    def __call__(self, token: str, audience: str) -> Mapping[str, Any]:
        claims = jwt.decode(
            token,
            self._key_for(token),
            algorithms=["RS256"],
            audience=audience,
            options={"require": ["exp", "aud", "iss", "email"]},
        )
        if claims.get("iss") not in GOOGLE_ISSUERS:
            raise jwt.InvalidIssuerError("not a Google token")
        return claims


def _bearer(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token else None


def _key_reminder(request: Request, container: Any) -> str:
    """Q199: the daily reminder check, after the purge. One fixed word; never raises."""
    try:
        sender = getattr(request.app.state, "key_reminder_sender", None)
        return str(container.send_key_reminder(sender))
    except Exception as exc:  # noqa: BLE001 - the purge succeeded; the type only goes to the log
        logger.error("key reminder check failed (%s)", type(exc).__name__)
        return "failed"


def build_purge_router(audience: str | None, caller_email: str | None) -> APIRouter:
    """The router with the one route. With no audience or no caller configured every call is 403:
    the endpoint is closed until the owner sets both."""
    if not audience or not caller_email:
        logger.warning("hosted purge endpoint closed: FINHIVE_PURGE_AUDIENCE or CALLER is unset")
    router = APIRouter(prefix="/api/internal", tags=["internal"], include_in_schema=False)

    @router.post("/purge")
    def purge(request: Request, container: ContainerDep) -> Response:
        # The middleware leaves this route's rate limit to us (hfix1 S3): a call whose token we
        # do not accept is counted in the shared bucket, so anonymous floods still meet 429 and
        # the scheduler's verified call never does.
        count_unverified: Callable[[], bool] = request.scope.get(COUNT_UNVERIFIED, lambda: False)

        def refused(response: Response) -> Response:
            if count_unverified():
                return problem_response(
                    429, "rate_limited", "Too many requests", headers={"Retry-After": "60"}
                )
            return response

        if not audience or not caller_email:
            return refused(problem_response(403, "forbidden", "Not allowed"))
        token = _bearer(request.headers.get("authorization"))
        unauthorised = problem_response(
            401, "unauthorized", "Sign-in required", headers={"WWW-Authenticate": "Bearer"}
        )
        if token is None:
            return refused(unauthorised)
        verify: Verifier = request.app.state.oidc_verifier
        try:
            claims = verify(token, audience)
        except Exception as exc:  # noqa: BLE001 - any failure is "no usable token"; type only
            logger.warning("purge call refused: token not accepted (%s)", type(exc).__name__)
            return refused(unauthorised)
        if claims.get("email") != caller_email or claims.get("email_verified") is not True:
            logger.warning("purge call refused: token is for another caller")
            return refused(problem_response(403, "forbidden", "Not allowed"))
        try:
            purged = lifecycle.purge_expired_or_raise(container)
        except Exception as exc:  # noqa: BLE001 - answered with a fixed body; type only in the log
            # 5xx, so Cloud Scheduler retries and records a failure (a retention control that
            # fails must not look like success). No detail in the body.
            logger.error("purge call failed (%s)", type(exc).__name__)
            return problem_response(500, "purge_failed", "The purge did not run")
        return JSONResponse({"purged": purged, "key_reminder": _key_reminder(request, container)})

    return router
