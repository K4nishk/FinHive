"""The loopback socket and server settings every local FinHive server uses, and `EmbeddedApi`, the
app served from a background thread (wave 4, lane W4-0; decisions Q9 and Q84).

It lives here and not in `loan_manager.api` on purpose: it OPENS a listening socket, and the
security test `test_the_api_package_makes_no_outbound_call` keeps every module of the API package
free of `socket`. The API package serves requests; `web_service` and this module decide where
they are served. Since the desktop went (Q208), `EmbeddedApi` serves the browser journeys and the
server tests.
"""

from __future__ import annotations

import errno
import logging
import socket
import sys
import threading
from typing import Any

logger = logging.getLogger(__name__)


STOP_WAIT_SECONDS = 5.0
_LOOPBACK = "127.0.0.1"
# What a bind says when another program already holds the port. On Windows the socket is made
# exclusive (below), and a clash then reads as "access denied".
_IN_USE = {errno.EADDRINUSE}
if sys.platform == "win32":  # pragma: no cover - Windows only
    _IN_USE |= {errno.EACCES, errno.WSAEADDRINUSE, errno.WSAEACCES}


DEFAULT_PORT = 8765  # api.app.LOCAL_PORT; repeated so a broken API package cannot stop this module


def port_in_use_message(port: int) -> str:
    """The one sentence the desktop's status bar shows when the port is taken (owner-approved
    wording, wave 4): for the real port it reads "Web API not started: port 8765 is in use."."""
    return f"Web API not started: port {port} is in use."


def port_in_use(exc: OSError) -> bool:
    """True when a failed bind means another program already holds the port."""
    return exc.errno in _IN_USE


def bind_loopback(port: int, host: str = _LOOPBACK) -> socket.socket:
    """A listening socket on `127.0.0.1:port` (0 = any free port), made in the calling thread so a
    clash is known at once. Any other host is refused. Raises the bind's OSError (`port_in_use`
    tells a clash from the rest). Shared by the desktop's API and the web service (lane SYNC)."""
    if host != _LOOPBACK:
        raise ValueError("the web API binds 127.0.0.1 only")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":  # pragma: no cover - Windows only
            # SO_REUSEADDR on Windows lets a second program share the port: refuse that.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # a port in TIME_WAIT
        sock.bind((host, port))
        sock.listen(128)
    except BaseException:
        sock.close()
        raise
    return sock


def server_config(app: Any, *, graceful_seconds: float | None = None) -> Any:
    """The uvicorn settings of every FinHive web server on this PC (the desktop's API and the web
    service): imports uvicorn, so call it inside the caller's own guard.

    log_config=None: uvicorn must not replace the app's logging. No access log: it prints each URL
    with its query string, and a query can carry a borrower name. `proxy_headers=False`: no proxy
    stands in front; with the default (True) uvicorn takes the client address from X-Forwarded-For
    when the caller is 127.0.0.1, which is every local program, and a changing header would defeat
    the per-client 429 (S3). `graceful_seconds` caps the wait for open requests at shutdown (None:
    uvicorn waits for them; the desktop's own `stop()` caps it instead)."""
    import uvicorn

    return uvicorn.Config(
        app,
        log_config=None,
        log_level="warning",
        access_log=False,
        loop="asyncio",
        ws="none",
        proxy_headers=False,
        timeout_graceful_shutdown=graceful_seconds,
    )


class EmbeddedApi:
    """The HTTP API, served by the desktop process on `127.0.0.1:8765` from a background thread.

    Built from the desktop's OWN `Container` (Q84: one process writes the ledger, with one
    engine, one metrics writer and one spend meter), so `start()` runs no start-up step again:
    the desktop upgraded the ledger before it got here.

    - The socket is bound here, in the calling thread, before the server thread starts, so "the
      port is in use" is known at once and answered without a traceback. It binds the loopback
      address only: any other host is refused when the object is built.
    - `start()` never raises and never stops the desktop, whatever fails: a missing uvicorn, an
      error while importing `loan_manager.api`, a bad bind. It returns `"started"`,
      `"port_in_use"` (one log line; the caller shows `port_in_use_message`) or `"failed"` (one
      log line with the error TYPE only; the caller shows its "details are in the log" line).
    - `stop()` asks the server to exit and waits at most `STOP_WAIT_SECONDS`. The caller then
      runs `Container.shutdown()`, once, which joins the metrics writer before it disposes the
      engine (the wave 2 lesson). Safe to call twice, and when `start()` did not start anything.
    """

    def __init__(
        self,
        container: Any,
        *,
        host: str = _LOOPBACK,
        port: int | None = None,
        recovery_pending: bool = False,
    ) -> None:
        if host != _LOOPBACK:
            raise ValueError("the embedded API binds 127.0.0.1 only")
        self._container = container
        self._host = host
        self._port = port
        self._recovery_pending = recovery_pending
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._socket: socket.socket | None = None

    @property
    def port(self) -> int | None:
        """The port it is listening on (after `start()`), whatever was asked for (0 = any)."""
        return self._socket.getsockname()[1] if self._socket is not None else None

    @property
    def requested_port(self) -> int:
        """The port `start()` tries: the one asked for, else the API's own (8765)."""
        if self._port is not None:
            return self._port
        try:
            from loan_manager.api.app import LOCAL_PORT
        except Exception:  # noqa: BLE001 - an API package that will not import: `start()` says so
            return DEFAULT_PORT
        return LOCAL_PORT

    def _bind(self, port: int) -> socket.socket:
        return bind_loopback(port, self._host)

    def start(self) -> str:
        port = self.requested_port
        try:
            # Inside the guard: a missing uvicorn or an error in `loan_manager.api` must leave
            # the desktop running (S1 of the review).
            import uvicorn

            from loan_manager.api.app import create_embedded_app
        except Exception as exc:  # noqa: BLE001 - the desktop starts without the API
            logger.warning("Web API not started: import failed (%s)", type(exc).__name__)
            return "failed"
        try:
            self._socket = self._bind(port)
        except OSError as exc:
            if port_in_use(exc):
                logger.warning("Web API not started: port %d is in use", port)
                return "port_in_use"
            logger.warning("Web API not started: the socket failed (%s)", type(exc).__name__)
            return "failed"
        try:
            # Everything the app shares is built HERE, on the calling (Qt) thread, before the
            # server thread exists (S5): `create_embedded_app` does it.
            app = create_embedded_app(
                self._container,
                recovery_pending=self._recovery_pending,
                port=self._socket.getsockname()[1],
            )
            config = server_config(app)  # no proxy headers, no access log (S3)
            self._server = uvicorn.Server(config)
            self._thread = threading.Thread(
                target=self._serve, name="finhive-web-api", daemon=True
            )
            self._thread.start()
        except Exception as exc:  # noqa: BLE001 - the desktop starts without the API
            logger.warning("Web API not started: %s", type(exc).__name__)
            self._close_socket()
            return "failed"
        return "started"

    def _serve(self) -> None:
        try:
            self._server.run(sockets=[self._socket])
        except BaseException as exc:  # noqa: BLE001 - a thread must not end in a traceback
            logger.warning("Web API stopped: %s", type(exc).__name__)

    def wait_started(self, seconds: float = 10.0) -> bool:
        """True once the server answers (for tests and the self-check); False if it does not."""
        import time

        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._server is not None and self._server.started:
                return True
            if self._thread is not None and not self._thread.is_alive():
                return False
            time.sleep(0.01)
        return False

    def _close_socket(self) -> None:
        sock, self._socket = self._socket, None
        if sock is not None:
            try:
                sock.close()
            except OSError as exc:  # noqa: BLE001 - nothing left to do with it
                logger.debug("web API socket not closed: %s", type(exc).__name__)

    def stop(self) -> bool:
        """Ask the server to exit and wait at most `STOP_WAIT_SECONDS` for its thread. True when
        it has stopped (or never started). Never raises."""
        server, thread = self._server, self._thread
        self._server = self._thread = None
        if server is None or thread is None:
            self._close_socket()
            return True
        server.should_exit = True
        thread.join(STOP_WAIT_SECONDS)
        stopped = not thread.is_alive()
        if not stopped:
            server.force_exit = True  # drop what is still open; the desktop is closing
            logger.warning("Web API did not stop within %.0f s", STOP_WAIT_SECONDS)
        self._close_socket()
        return stopped
