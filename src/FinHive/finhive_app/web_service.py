"""The web app as its own service on this PC, without the desktop window (wave 4, lane SYNC;
decisions Q124 option a, Q125).

    python -m finhive_app.web_service [--open-browser] [--keep-window]

It serves the SAME app the desktop hosts (`create_embedded_app`: the same routers, the built web
app, the Host guard, the hardening headers and CSP, no API docs, the hourly expiry purge) on
127.0.0.1:8765 only, from the same data folder, key and ledger (`FINHIVE_DATA_DIR`,
`FINHIVE_DB_PATH`). Nothing on its path imports Qt, so a container can run it later (lane PG,
Track H). It sits outside `finhive_app/api/` for the reason `embedded_api.py` does: it opens a
listening socket, and the API package may not touch `socket`.

Start-up is the API's own headless start (`api.lifecycle.start_runtime`: the recovery-file check,
the key, the refusals, the ledger upgrade under the #111 lock, the metrics, the status recompute),
then the app's lifespan purges expired reports before the first request and about once an hour.
Shutdown on Ctrl+C, or when its console window is closed on Windows: the server stops first, then
the Container once (`Container.shutdown`: the metrics writer is joined before the engine goes),
the order the desktop keeps (W4-0).

`--open-browser` opens the web app in the browser once the server answers (and, when another
FinHive already serves the port, opens that one). `--keep-window` is for the Windows launcher's
minimised window: a refusal brings the window back and waits for Enter, so the message is seen.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from logging.handlers import RotatingFileHandler
from types import SimpleNamespace
from typing import Any

from finhive_app.embedded_api import (
    bind_loopback,
    port_in_use,
    port_in_use_message,
    server_config,
)

logger = logging.getLogger(__name__)

PORT = 8765  # the desktop's own port (`api.app.LOCAL_PORT`); the same rules apply
WINDOW_TITLE = "FinHive Web - close to stop"
LOG_NAME = "web-service.log"  # its own file: two processes never rotate one log between them
# Open requests get this long at shutdown. Windows ends a process about 5 s after its console
# window is closed, and the Container still has to shut down after the server.
GRACEFUL_SECONDS = 2.0
CLOSE_WAIT_SECONDS = 4.5
HEALTH_TIMEOUT_SECONDS = 2.0  # how long a port's program has to say it is a FinHive

# Windows console events (wincon.h) that end the process: the window closed, sign-out, shut down.
CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT = 2, 5, 6
_CLOSING = {CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT}
SW_RESTORE = 9


def address(port: int) -> str:
    return f"http://127.0.0.1:{port}/"


def ready_message(port: int) -> str:
    return (
        f"FinHive Web is running at {address(port)}\n"
        "To stop it, close this window (or press Ctrl+C)."
    )


def already_open_message(port: int) -> str:
    return f"FinHive is already open: the web app is at {address(port)}"


STOPPED_MESSAGE = "FinHive Web stopped."
LOCKED_MESSAGE = "FinHive is locked: its key is not there. Plug in your key drive."


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="finhive_app.web_service",
        description="Serve the FinHive web app on 127.0.0.1.",
        allow_abbrev=False,
    )
    parser.add_argument("--open-browser", action="store_true", dest="open_browser")
    parser.add_argument("--keep-window", action="store_true", dest="keep_window")
    return parser.parse_args(list(argv))


def requested_port() -> int:
    """8765, as the desktop uses; a launcher self-check run serves on any free port instead."""
    from finhive_app.selfcheck import is_selfcheck_run

    return 0 if is_selfcheck_run() else PORT


def setup_service_logging() -> None:
    """The log goes to `<data>/logs/web-service.log`, not the desktop's `app.log`: a rotating log
    shared by two running processes cannot rotate on Windows (the other one holds it open). The
    window shows warnings only. Called before `start_runtime`, whose `setup_logging` then leaves
    the handlers alone."""
    from finhive_app.config import LOG_BACKUP_COUNT, LOG_DIR, LOG_MAX_BYTES

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    to_file = RotatingFileHandler(
        LOG_DIR / LOG_NAME, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8"
    )
    to_file.setFormatter(formatter)
    to_window = logging.StreamHandler()
    to_window.setLevel(logging.WARNING)
    to_window.setFormatter(formatter)
    root.addHandler(to_file)
    root.addHandler(to_window)


def start_up() -> tuple[Any, bool]:
    """The headless start (`start_runtime`, the API's own), returning the Container and whether an
    approval-recovery file was waiting. Raises `StartupError` (a fixed sentence: the step and the
    error type) when it refuses; nothing is left open then."""
    from finhive_app.api.lifecycle import start_runtime

    holder = SimpleNamespace(state=SimpleNamespace(recovery_pending=False, metrics=None))
    container = start_runtime(holder)  # only `app.state` is used: no FastAPI app is needed yet
    return container, bool(holder.state.recovery_pending)


def finhive_answers(port: int, timeout: float | None = None) -> bool:
    """True when the program on `127.0.0.1:port` is a FinHive (its health route says so)."""
    url = f"http://127.0.0.1:{port}/api/admin/health"
    try:
        wait = HEALTH_TIMEOUT_SECONDS if timeout is None else timeout
        with urllib.request.urlopen(url, timeout=wait) as answer:  # noqa: S310 - loopback
            body = json.loads(answer.read(4096) or b"{}")
    except urllib.error.HTTPError as refused:  # a locked FinHive answers 423 (lane KEY)
        return refused.code == 423 and _says_locked(refused)
    except Exception:  # noqa: BLE001 - anything else on the port is simply "not FinHive"
        return False
    return isinstance(body, dict) and body.get("status") == "ok" and "ledger_revision" in body


def _says_locked(refused: Any) -> bool:
    try:
        return json.loads(refused.read(4096)).get("code") == "key_locked"
    except Exception:  # noqa: BLE001 - not our problem body
        return False


def chosen_ledger() -> bool:
    """True when this run was asked for a particular ledger (`FINHIVE_DB_PATH`, which `web demo`
    sets), so it cannot assume the FinHive already on the port serves the same one."""
    return bool(os.environ.get("FINHIVE_DB_PATH", "").strip())


def _make_server(config: Any, on_started: Callable[[], None] | None) -> Any:
    import uvicorn

    class Server(uvicorn.Server):
        """uvicorn's server, with one hook once it serves (the lifespan, and so the start-up
        purge, has run by then)."""

        async def startup(self, sockets: list | None = None) -> None:
            await super().startup(sockets=sockets)
            if self.started and not self.should_exit and on_started is not None:
                import asyncio

                await asyncio.to_thread(on_started)

    return Server(config)


class WebService:
    """The app on a bound loopback socket, served in the calling thread until it is stopped.

    `run()` blocks. In the main thread uvicorn turns Ctrl+C (and SIGTERM, and Ctrl+Break on
    Windows) into a graceful stop; `stop()` asks for one from any other thread (the Windows close
    handler, a test). It never shuts the Container down: its owner does, after `run()` returns."""

    def __init__(
        self,
        container: Any,
        sock: Any,
        *,
        recovery_pending: bool = False,
        on_started: Callable[[], None] | None = None,
        app: Any = None,
    ) -> None:
        from finhive_app.api.app import create_embedded_app

        self.port: int = sock.getsockname()[1]
        self._sock = sock
        # `app` is the key gate (lane KEY), which builds the embedded app itself, at the start
        # or when a locked FinHive finds its key.
        self.app = (
            create_embedded_app(container, recovery_pending=recovery_pending, port=self.port)
            if app is None
            else app
        )
        self._server = _make_server(
            server_config(self.app, graceful_seconds=GRACEFUL_SECONDS), on_started
        )

    def run(self) -> None:
        # uvicorn stops gracefully on Ctrl+C, then raises it again for the caller: that is done.
        with contextlib.suppress(KeyboardInterrupt):
            self._server.run(sockets=[self._sock])

    def stop(self) -> None:
        self._server.should_exit = True


def install_close_handler(
    stop: Callable[[], None],
    finished: threading.Event,
    *,
    platform: str = sys.platform,
    kernel32: Any = None,
    make_callback: Callable[[Callable[[int], int]], Any] | None = None,
) -> Any:
    """Windows: closing the console window gives the process about 5 s, and Python cannot act on
    it as a signal before Windows ends it. So a console handler asks the server to stop and WAITS
    (at most `CLOSE_WAIT_SECONDS`) for `finished`, which is set once the Container has shut down;
    only then does Windows end the process. Ctrl+C and Ctrl+Break are left to uvicorn (False).
    Returns the registered callback (the caller keeps it alive), or None: not Windows, or the
    registration failed (logged). `kernel32` and `make_callback` are injectable for tests."""
    if platform != "win32":
        return None
    if kernel32 is None or make_callback is None:  # pragma: no cover - the real Windows objects
        import ctypes

        # By name, as `windows_acl.py` does (`ctypes.windll` is banned by the supply-chain test).
        kernel32 = kernel32 or ctypes.WinDLL("kernel32", use_last_error=True)
        make_callback = make_callback or ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

    def on_console_event(ctrl_type: int) -> int:
        if ctrl_type not in _CLOSING:
            return 0  # Ctrl+C, Ctrl+Break: uvicorn's own signal handling stops the server
        stop()
        finished.wait(CLOSE_WAIT_SECONDS)
        return 1

    callback = make_callback(on_console_event)
    if not kernel32.SetConsoleCtrlHandler(callback, 1):
        logger.warning("web service: the window-close handler was not installed")
        return None
    return callback


def show_window(
    *, platform: str = sys.platform, kernel32: Any = None, user32: Any = None
) -> bool:
    """Windows: bring this process's minimised console window back, so a refusal is seen. True
    when a window was asked to show. Never raises."""
    if platform != "win32":
        return False
    try:
        if kernel32 is None or user32 is None:  # pragma: no cover - the real Windows objects
            import ctypes

            kernel32 = kernel32 or ctypes.WinDLL("kernel32", use_last_error=True)
            user32 = user32 or ctypes.WinDLL("user32", use_last_error=True)
        window = kernel32.GetConsoleWindow()
        if not window:
            return False
        user32.ShowWindow(window, SW_RESTORE)
        return True
    except Exception as exc:  # noqa: BLE001 - the message is printed anyway
        logger.warning("web service: the window could not be shown (%s)", type(exc).__name__)
        return False


def _refuse(message: str, args: argparse.Namespace, wait: Callable[[str], Any]) -> int:
    print(f"\n{message}\n", file=sys.stderr)
    if args.keep_window:
        show_window()
        with contextlib.suppress(EOFError, KeyboardInterrupt):
            wait("Press Enter to close this window.")
    return 1


def main(
    argv: Sequence[str] | None = None,
    *,
    port: int | None = None,
    open_url: Callable[[str], Any] | None = None,
    wait: Callable[[str], Any] = input,
) -> int:
    """Run the service until it is stopped; returns the exit code (0 stopped cleanly or another
    FinHive already serves the port, 1 refused). `port`, `open_url` and `wait` are for tests."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if open_url is None:
        import webbrowser

        open_url = webbrowser.open
    setup_service_logging()
    port = requested_port() if port is None else port

    # Q160 (lane W-ACCT): one FinHive process at a time. The slot is claimed before the port, the
    # key or the ledger, and held until the service ends. A FinHive already open that serves the
    # port is opened in the browser, as before (SYNC); one that does not is refused.
    from finhive_app.infrastructure import single_instance

    try:
        single_instance.claim_for_process()
    except single_instance.AlreadyOpenError:
        logger.warning("Web service not started: FinHive is already open")
        if port and finhive_answers(port):
            return _open_running(port, args, open_url, wait)
        return _refuse(SERVICE_ALREADY_OPEN, args, wait)
    except OSError as exc:
        logger.warning("Web service not started: no instance slot (%s)", type(exc).__name__)
        return _refuse(
            f"FinHive Web could not start: its data folder could not be used "
            f"({type(exc).__name__}).",
            args,
            wait,
        )
    from finhive_app.infrastructure.moved_data import MovedDataError, bring_data

    try:
        try:
            if bring_data():
                print("Your data from the older version was brought along.")
        except MovedDataError as exc:
            logger.error("Web service not started: the older version's data was not brought along")
            return _refuse(f"FinHive could not start: {exc}.", args, wait)
        except OSError as exc:
            logger.error("Web service not started: moving data failed (%s)", type(exc).__name__)
            return _refuse(
                "FinHive could not bring your data from the older version "
                f"({type(exc).__name__}). Nothing was deleted. Close every program that uses the "
                "FinHive folder, then start again.",
                args,
                wait,
            )
        return _serve(args, port, open_url, wait)
    finally:
        single_instance.release_for_process()


SERVICE_ALREADY_OPEN = (
    "FinHive is already open.\n"
    "Close the other FinHive window first, "
    "then start FinHive Web again."
)


def _open_running(
    port: int, args: argparse.Namespace, open_url: Callable[[str], Any], wait: Callable
) -> int:
    """A FinHive serves `port`: open it (SYNC), unless this run asked for a particular ledger."""
    if chosen_ledger():
        # Review N6: `web demo` (or any FINHIVE_DB_PATH) asked for a particular ledger, and the
        # FinHive on the port may be serving another one. Do not open it as if it were this one.
        return _refuse(
            f"FinHive is already open on port {port}, and it may be showing another "
            "ledger than the one you asked for.\nClose it, then start FinHive Web again.",
            args,
            wait,
        )
    print(already_open_message(port))
    if args.open_browser:
        open_url(address(port))
    return 0


def _serve(
    args: argparse.Namespace, port: int, open_url: Callable[[str], Any], wait: Callable
) -> int:
    try:
        sock = bind_loopback(port)
    except OSError as exc:
        if port_in_use(exc):
            logger.warning("Web service not started: port %d is in use", port)
            if finhive_answers(port):  # a FinHive from another data folder, or an older build
                return _open_running(port, args, open_url, wait)
            return _refuse(
                f"{port_in_use_message(port)}\nAnother program is using it. "
                "Close it, then start FinHive Web again.",
                args,
                wait,
            )
        logger.warning("Web service not started: the socket failed (%s)", type(exc).__name__)
        return _refuse(
            f"FinHive Web could not start: the port could not be opened ({type(exc).__name__}).",
            args,
            wait,
        )

    from finhive_app.api.key_gate import KeyGateApp
    from finhive_app.api.lifecycle import StartupError

    print("FinHive Web is starting...")
    try:
        gate = KeyGateApp(open_ledger=start_up, port=sock.getsockname()[1])
        gate.start()  # opens the ledger, or stays locked without touching it
    except StartupError as exc:
        sock.close()
        return _refuse(f"FinHive Web could not start: {exc}.", args, wait)
    except Exception as exc:  # noqa: BLE001 - any failure keeps the window open (review S1)
        sock.close()
        logger.error("Web service not started: start-up failed (%s)", type(exc).__name__)
        return _refuse(
            f"FinHive Web could not start ({type(exc).__name__}). "
            f"Details are in {LOG_NAME} in the logs folder.",
            args,
            wait,
        )
    except BaseException:  # Ctrl+C and the like: stop as before
        sock.close()
        raise

    finished = threading.Event()
    service = None
    try:
        bound = sock.getsockname()[1]

        def on_started() -> None:
            print(ready_message(bound))
            if gate.locked:
                print(LOCKED_MESSAGE)
            logger.info("Web service listening on 127.0.0.1:%s", bound)
            if args.open_browser:
                open_url(address(bound))

        service = WebService(gate.container, sock, on_started=on_started, app=gate)
        handler = install_close_handler(service.stop, finished)  # noqa: F841 - kept alive here
        service.run()
    finally:
        sock.close()
        gate.close()  # after the server: the metrics writer, then the engine (once)
        finished.set()
    print(STOPPED_MESSAGE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
