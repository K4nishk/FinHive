"""A Host-header allowlist for the API the desktop hosts (wave 4, lane W4-0; review item S4).

A web page can rebind its own name to 127.0.0.1 (DNS rebinding) and then reach the API as if it
were the page's own origin, so CORS does not stop it. Such a request still carries the page's
name in `Host`. The API answers only to the names a local program uses for this machine:
`127.0.0.1`, `localhost` and `[::1]`, each with or without the server's port. Anything else is
refused with 400 before routing, so no route, no sign-in and no health answer is reachable by name.

Not applied to `create_app` as such: the in-process TestClient sends `Host: testserver`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from loan_manager.api.errors import problem_response

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


def allowed_hosts(port: int) -> frozenset[str]:
    """Every Host value the API accepts for a server on `port` (lower case)."""
    return frozenset(name for host in LOOPBACK_NAMES for name in (host, f"{host}:{port}"))


class LoopbackHostGuard:
    """ASGI middleware: 400 for a request whose Host is not one of `allowed_hosts(port)` (or the
    hosted list given as `hosts`)."""

    def __init__(
        self,
        app: Callable[[Scope, Receive, Send], Awaitable[None]],
        port: int,
        hosts: frozenset[str] | None = None,
    ) -> None:
        """`hosts` is the hosted service's own list (`FINHIVE_ALLOWED_HOSTS`, H1 threat T1); with
        None the loopback names for `port` apply, as on the desktop."""
        self.app = app
        self._allowed = allowed_hosts(port) if hosts is None else frozenset(hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        host = dict(scope.get("headers", ())).get(b"host", b"").decode("latin-1").strip().lower()
        if host in self._allowed:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":  # none is served; refuse it all the same
            await send({"type": "websocket.close", "code": 1008})
            return
        refusal = problem_response(
            400,
            "bad_host",
            "Unexpected host",
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
        )
        await refusal(scope, receive, send)
