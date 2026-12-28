"""One pure-ASGI middleware around every HTTP request (wave 2, lane P).

It does three jobs, in one place so no response can skip any of them:

1. Headers on EVERY response (also errors and the docs): `X-Content-Type-Options: nosniff`
   and `Cache-Control: no-store` (identity and security data must not sit in a cache), plus the
   hardening three (`Permissions-Policy`, `Cross-Origin-Opener-Policy` and
   `Cross-Origin-Resource-Policy`; wave 4b, lane W-SEC).
2. An unhandled error becomes a 500 problem body with the exception TYPE name only. It is
   answered here, not by Starlette's outer handler, so the headers are on it. The log line
   names the type, the route template and the code locations, never `str(exc)`.
3. One metric per request, through the metrics sink on `app.state.metrics` (lane I's store).
   The key is the route TEMPLATE (`GET /api/securities/{ref}`), never the raw path, so a name or a
   reference id in a URL cannot reach a metric. Outcome: 2xx and 3xx `ok`, 4xx `refused`
   (counted apart from failures), 5xx and unhandled `error`.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import os
import time
import traceback
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from finhive_app.api.errors import problem_response, unhandled_problem
from finhive_app.application.interfaces.metrics import (
    OUTCOME_ERROR,
    OUTCOME_OK,
    OUTCOME_REFUSED,
)

logger = logging.getLogger(__name__)

# The ASGI shapes, spelled out here so the API does not import starlette.types directly
# (starlette is FastAPI's own dependency, not a requirement of this project).
Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# Hardening headers (wave 4b, lane W-SEC; OWASP Top 10:2025 A02). The desktop's pages and files
# (`static_web.py`) carry the same three, so a page and the API answer alike.
HARDENING_HEADERS = {
    # No powerful browser feature is used by the web app, so none may be asked for.
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    # No window another origin opened may hold a reference to this one.
    "Cross-Origin-Opener-Policy": "same-origin",
    # No other origin may load our responses (images, scripts, fetches without CORS).
    "Cross-Origin-Resource-Policy": "same-origin",
}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    **HARDENING_HEADERS,
}

KNOWN_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
UNMATCHED = "<unmatched>"  # a request no route matched: its path is attacker text, so unkeyed
OTHER_METHOD = "OTHER"

# OWASP API4 (added by lane R1, the first route with a body): a request that can carry a body
# is refused above its route's cap (413: MAX_BODY_BYTES unless ROUTE_BODY_CAPS names the route),
# and a client that sends more than MAX_BODY_REQUESTS of them in BODY_WINDOW_SECONDS meets 429.
# Local phase: the key is the peer address, so it is one bucket on 127.0.0.1. Hosted-phase debt:
# key it by user and organisation.
BODY_FREE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MAX_BODY_BYTES = 256 * 1024  # the default cap of every route
# A per-route cap (wave 3, lane W0): the exact path -> bytes. A route not named here has the
# default above. The middleware runs before routing, so a cap is keyed by the PATH, not by a
# route template; a route with a path parameter would need a pattern, and none has a body cap yet.
ROUTE_BODY_CAPS: dict[str, int] = {
    "/api/imports": 5 * 1024 * 1024,  # a CSV or XLSX upload (R6.3)
    "/api/people/pan-imports": 5 * 1024 * 1024,  # the owner's sheet of PANs (Q215)
    "/api/people/pan": 4 * 1024,
    # Sign-in bodies are a few hundred bytes (wave 4, lane W-S): 4 KiB is generous.
    "/api/auth/token": 4 * 1024,
    # Lane KEY: a folder path, a password and two words; a restore also carries the backup file.
    "/api/key/move": 4 * 1024,
    "/api/security/ask-key": 4 * 1024,
    "/api/key/place-check": 4 * 1024,
    "/api/key/look-again": 1024,
    "/api/key/restore": 16 * 1024,
    "/api/auth/refresh": 4 * 1024,
    "/api/auth/sign-out": 4 * 1024,
    "/api/auth/setup": 4 * 1024,  # the first owner: an email and a password
    # Lane W-ACCT: the current password and a kind, a few hundred bytes.
    "/api/account/password": 4 * 1024,
    "/api/account/team": 4 * 1024,  # add a member: an email, a role, the adder's password
    # Fix cycle (Q182): the owner's current password before the key backup.
    "/api/account/key/backup": 4 * 1024,
}
MAX_BODY_REQUESTS = 120
BODY_WINDOW_SECONDS = 60.0
# Hosted mode (lane HFIX-FU, hfix1 S2): the most buckets kept at once. An attacker who cycles
# addresses can fill the store; past the cap the least recently used bucket goes, so memory stays
# bounded.
MAX_BUCKETS = 10_000
# Hosted mode (hfix1 S3): paths whose rate limit the ROUTE applies, only to the calls it does not
# verify. The scheduler's purge call carries a Google token the middleware cannot check; the
# route counts the calls whose token fails, in the same bucket (`scope[COUNT_UNVERIFIED]`).
COUNTED_BY_ROUTE = frozenset({"/api/internal/purge"})
COUNT_UNVERIFIED = "finhive_count_unverified"


class _BodyTooLarge(Exception):
    """Raised from `receive` when a streamed body passes the route's cap."""


def body_cap_for(path: str, caps: dict[str, int] | None = None) -> int:
    """The most bytes a request to `path` may carry: its entry in `ROUTE_BODY_CAPS` (a
    trailing slash does not matter), else MAX_BODY_BYTES. Both are read at call time."""
    table = ROUTE_BODY_CAPS if caps is None else caps
    return table.get(path.rstrip("/") or "/", MAX_BODY_BYTES)


def endpoint_key(scope: Scope) -> str:
    """`GET /api/securities/{ref}` for a matched route, `<unmatched>` for a 404. The method of a
    matched route is bounded to the standard verbs so a made-up verb cannot mint new keys."""
    route = scope.get("route")
    template = getattr(route, "path_format", None) or getattr(route, "path", None)
    if not template:
        return UNMATCHED
    method = scope.get("method", "")
    return f"{method if method in KNOWN_METHODS else OTHER_METHOD} {template}"


def outcome_for(status: int | None) -> str:
    if status is None or status >= 500:
        return OUTCOME_ERROR
    return OUTCOME_REFUSED if status >= 400 else OUTCOME_OK


def _with_security_headers(raw: Any) -> list[tuple[bytes, bytes]]:
    """The response's raw ASGI headers with ours set (ours replace any the route set)."""
    ours = {
        name.lower().encode("latin-1"): value.encode("latin-1")
        for name, value in SECURITY_HEADERS.items()
    }
    kept = [(k, v) for k, v in raw if k.lower() not in ours]
    return kept + list(ours.items())


def _frames(exc: BaseException, limit: int = 4) -> str:
    """`file.py:12 in func` for the last frames of our own code: where it broke, with no
    message and no source text (a source line can hold a value)."""
    own = [f for f in traceback.extract_tb(exc.__traceback__) if "site-packages" not in f.filename]
    frames = own[-limit:]
    return "; ".join(f"{os.path.basename(f.filename)}:{f.lineno} in {f.name}" for f in frames)


def _capped(receive: Receive, limit: int, on_exceed: Callable[[], None] | None = None) -> Receive:
    seen = 0

    async def capped() -> Message:
        nonlocal seen
        message = await receive()
        if message["type"] == "http.request":
            seen += len(message.get("body", b""))
            if seen > limit:
                if on_exceed is not None:
                    on_exceed()
                raise _BodyTooLarge
        return message

    return capped


# Hosted mode (H1 threat model T3): behind Cloud Run and the Cloudflare Pages Function every peer
# is the proxy. The Function sets these two headers; the API believes the first only when the
# second equals the shared secret `FINHIVE_PROXY_KEY`. `X-Forwarded-For` is never read.
CLIENT_IP_HEADER = b"x-finhive-client-ip"
PROXY_KEY_HEADER = b"x-finhive-proxy-key"


def bucket_key(address: str, *, hosted: bool) -> str:
    """The rate-limit key of a client address. Hosted mode counts an IPv6 client by its /64
    (one host owns a whole /64, so a /128 key lets it rotate addresses for free); IPv4 and the
    desktop path count by the address itself."""
    if not hosted:
        return address
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return address


class ApiPlatformMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        from finhive_app import config

        self.app = app
        self._hosted = config.hosted_mode()
        # T10: hosted mode only; None = no time limit (the desktop and FinHive Web).
        self._timeout: float | None = config.request_timeout_seconds()
        # Least recently used first, so idle buckets sit at the front and go first.
        self._recent: OrderedDict[str, deque[float]] = OrderedDict()
        key = config.proxy_key()
        self._proxy_key = key.encode("utf-8") if key else None
        if config.hosted_mode() and self._proxy_key is None:
            logger.warning("hosted mode without FINHIVE_PROXY_KEY: every client is the proxy")

    def _behind_proxy(self, scope: Scope) -> Scope:
        """The scope with `client` set to the address the Pages Function reported, when the
        request carries the right proxy key and exactly one valid client address. Otherwise the
        scope as it came (the peer address). Every later reader of the client address (the
        rate limit here, the sign-in throttle, the account routes) then sees the real client."""
        if self._proxy_key is None:
            return scope
        headers = scope.get("headers", ())
        keys = [v for k, v in headers if k.lower() == PROXY_KEY_HEADER]
        addresses = [v for k, v in headers if k.lower() == CLIENT_IP_HEADER]
        if len(keys) != 1 or len(addresses) != 1:
            return scope
        if not hmac.compare_digest(keys[0], self._proxy_key):
            return scope
        try:
            address = str(ipaddress.ip_address(addresses[0].decode("ascii").strip()))
        except ValueError:
            return scope
        return {**scope, "client": (address, 0)}

    def _rate_limited(self, scope: Scope) -> bool:
        client = scope.get("client")
        key = bucket_key(client[0] if client else "", hosted=self._hosted)
        now = time.monotonic()
        self._drop_idle(now)
        window = self._recent.get(key)
        if window is None:
            while len(self._recent) >= MAX_BUCKETS:
                self._recent.popitem(last=False)
            window = self._recent[key] = deque()
        self._recent.move_to_end(key)
        while window and now - window[0] > BODY_WINDOW_SECONDS:
            window.popleft()
        if len(window) >= MAX_BODY_REQUESTS:
            return True
        window.append(now)
        return False

    def _counted_by_route(self, scope: Scope) -> bool:
        return self._hosted and str(scope.get("path", "")) in COUNTED_BY_ROUTE

    def _drop_idle(self, now: float) -> None:
        """Forget the buckets whose newest request is older than the window (from the front:
        the least recently used come first, so this stops at the first live one)."""
        while self._recent:
            oldest = next(iter(self._recent.values()))
            if oldest and now - oldest[-1] <= BODY_WINDOW_SECONDS:
                return
            self._recent.popitem(last=False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        scope = self._behind_proxy(scope)

        started_at = time.perf_counter()
        status: int | None = None
        error_type: str | None = None
        response_started = False
        exceeded = False  # a streamed body passed its cap (set by `_capped`)
        swallowed = False  # the route's answer to that cut-off body was dropped: 413 goes instead

        def body_exceeded() -> None:
            nonlocal exceeded
            exceeded = True

        async def send_with_headers(message: Message) -> None:
            nonlocal status, response_started, swallowed
            if exceeded and not response_started and not swallowed:
                # FastAPI turns the cut-off read into its own 400. The cap's answer is 413.
                swallowed = True
            if swallowed:
                return
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                message["headers"] = _with_security_headers(message.get("headers", ()))
            await send(message)

        refusal = None
        if scope.get("method") not in BODY_FREE_METHODS:
            limit = body_cap_for(str(scope.get("path", "")))
            declared = dict(scope.get("headers", ())).get(b"content-length", b"")
            if declared.isdigit() and int(declared) > limit:
                refusal = problem_response(413, "payload_too_large", "Request too large")
            elif self._counted_by_route(scope):
                scope = {**scope, COUNT_UNVERIFIED: lambda s=scope: self._rate_limited(s)}
                receive = _capped(receive, limit, body_exceeded)
            elif self._rate_limited(scope):
                refusal = problem_response(
                    429, "rate_limited", "Too many requests", headers={"Retry-After": "60"}
                )
            else:
                receive = _capped(receive, limit, body_exceeded)
        elif self._hosted:
            # T10: no route reads a body on a GET, HEAD or OPTIONS, so a body there is abuse. It
            # gets the default cap and no rate-limit slot.
            declared = dict(scope.get("headers", ())).get(b"content-length", b"")
            if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
                refusal = problem_response(413, "payload_too_large", "Request too large")
            else:
                receive = _capped(receive, MAX_BODY_BYTES, body_exceeded)
        if refusal is not None:
            await refusal(scope, receive, send_with_headers)
            self._record(scope, status, None, started_at)
            return

        # T10 and what it does NOT do (C2 review S2): `asyncio.timeout` ends the ANSWER, not the
        # work. Cancellation reaches an `async def` route at its next await, but 94 of 95 routes
        # are sync `def` and run on AnyIO's worker threads, which nothing can stop: the thread
        # runs on, commits, and spends model credit, until the work ends by itself or Cloud Run's
        # `--timeout` kills the instance's request. So the work is bounded at its source instead,
        # each below this limit (`config.model_call_timeout_cap_seconds`, `agent_turn_budget_
        # seconds`, `statement_timeout_ms`): the LLM client's timeout, the agent turn's budget
        # and Postgres's `statement_timeout`. A client that sees the 504 may retry: a write that
        # may have landed is protected by `If-Match` / `row_version`, not by this timeout.
        try:
            cutoff = asyncio.timeout(self._timeout)  # None: no deadline
            try:
                async with cutoff:
                    await self.app(scope, receive, send_with_headers)
            except TimeoutError:
                if not cutoff.expired():
                    raise
                # T10: the request ran past the limit. Our own 504 if nothing was sent yet;
                # else the response is cut off (the log has the route only).
                logger.warning("request past its time limit: %s", endpoint_key(scope))
                if response_started:
                    self._record(scope, status, "RequestTimeout", started_at)
                    return
                await problem_response(504, "request_timeout", "Request took too long")(
                    scope, receive, send_with_headers
                )
                self._record(scope, status, "RequestTimeout", started_at)
                return
            if swallowed:
                swallowed, exceeded = False, False
                await problem_response(413, "payload_too_large", "Request too large")(
                    scope, receive, send_with_headers
                )
        except _BodyTooLarge:
            if response_started:
                self._record(scope, status, "BodyTooLarge", started_at)
                return
            exceeded = False  # the 413 below is the answer: let it through `send_with_headers`
            await problem_response(413, "payload_too_large", "Request too large")(
                scope, receive, send_with_headers
            )
        except Exception as exc:  # noqa: BLE001 - answered below, never shown to the client
            error_type = type(exc).__name__
            logger.error("unhandled %s in %s (%s)", error_type, endpoint_key(scope), _frames(exc))
            if response_started:
                # Too late for an error body. Do NOT re-raise: the server would print the
                # exception, message included, to the console. The client sees a cut-off
                # response; the log has the type and the route only.
                self._record(scope, status, error_type, started_at)
                return
            await unhandled_problem(exc)(scope, receive, send_with_headers)
        self._record(scope, status, error_type, started_at)

    @staticmethod
    def _record(
        scope: Scope, status: int | None, error_type: str | None, started_at: float
    ) -> None:
        """Never raises: a metrics fault must not change a response."""
        try:
            app: Any = scope.get("app")
            sink = getattr(getattr(app, "state", None), "metrics", None)
            if sink is None:
                return
            outcome = OUTCOME_ERROR if error_type else outcome_for(status)
            sink.record_use_case(
                endpoint_key(scope),
                round((time.perf_counter() - started_at) * 1000),
                outcome,
                error_type,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("request metric not recorded: %s", type(exc).__name__)
