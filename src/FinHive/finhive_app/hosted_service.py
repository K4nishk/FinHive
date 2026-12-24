"""The hosted API as a container entry point (lane DEMO-CLOUD; lane H2's Dockerfile; H1 threats).

    python -m finhive_app.hosted_service

Serves the SAME app the desktop hosts (`create_embedded_app`: the same routers, the Host guard with
the hosted allowed hosts (T1), no API docs (T9), the hardening headers, the hourly expiry purge) on
`$PORT` (Cloud Run sets it; 8080 otherwise), on every interface: behind Cloud Run's front end the
container cannot be reached any other way. It refuses to start outside hosted mode, so the
desktop's loopback-only rule (Q9, Q84) is never loosened by accident: this file is the one place
besides `api/app.py` that names every interface, and nothing but the container image runs it.

Start-up is the headless one (`web_service.start_up` -> `api.lifecycle.start_runtime`: the key,
the T12 demo gate, the ephemeral demo seed when `FINHIVE_DEMO_EPHEMERAL=1`, the ledger upgrade).
One worker, one process (Q160, T3): the single-instance slot is held for the whole run.
No Qt is imported on this path.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Sequence
from typing import Any

from finhive_app import config

logger = logging.getLogger(__name__)

DEFAULT_PORT = 8080
ALL_INTERFACES = "0.0.0.0"  # noqa: S104 - hosted mode only, behind Cloud Run's front end
GRACEFUL_SECONDS = 8.0  # Cloud Run gives a stopping instance 10 s

NOT_HOSTED = (
    f"the hosted service starts only with {config.HOSTED_ENV}=1: this is the container's entry "
    "point, not the desktop's"
)


def port_from(env: Any = None) -> int:
    """`$PORT` (Cloud Run sets it), else 8080. A value that is not a port is a refusal."""
    env = os.environ if env is None else env
    raw = str(env.get("PORT", "")).strip()
    if not raw:
        return DEFAULT_PORT
    if not raw.isdigit() or not 0 < int(raw) < 65536:
        raise ValueError("PORT is not a port number")
    return int(raw)


def serve(app: Any, port: int) -> None:
    """Run `app` on every interface at `port`, in the calling (main) thread, until SIGTERM or
    Ctrl+C. One worker; no access log (a URL can carry a borrower name); no proxy headers."""
    import uvicorn

    from finhive_app.embedded_api import server_config

    config = server_config(app, graceful_seconds=GRACEFUL_SECONDS)
    config.host = ALL_INTERFACES
    config.port = port
    uvicorn.Server(config).run()


def _guarded(app: Any, container: Any) -> Any:
    """The app behind the two guards only this service has: a call must come through the site, and
    a visitor of the demo cannot change its shared accounts."""
    from finhive_app.api.demo_ephemeral import SharedAccountsGuard, demo_ephemeral
    from finhive_app.api.host_guard import ProxyKeyGuard

    if demo_ephemeral():
        app = SharedAccountsGuard(app, container)
    return ProxyKeyGuard(app, config.proxy_key() or "")  # start-up refused a missing key


def main(argv: Sequence[str] | None = None, *, run: Callable[[Any, int], None] = serve) -> int:
    """Returns the exit code (0 stopped, 1 refused). `run` is for tests."""
    from finhive_app.api.lifecycle import StartupError

    if not config.hosted_mode():
        print(f"FinHive hosted service could not start: {NOT_HOSTED}.", file=sys.stderr)
        return 1
    try:
        port = port_from()
    except ValueError as exc:
        print(f"FinHive hosted service could not start: {exc}.", file=sys.stderr)
        return 1
    # No allowed hosts (T1) and no proxy key (T3) are refused by `start_runtime`, before it seeds,
    # opens or writes anything.
    from finhive_app.infrastructure import single_instance
    from finhive_app.web_service import setup_service_logging, start_up

    setup_service_logging()
    try:
        single_instance.claim_for_process()
    except (single_instance.AlreadyOpenError, OSError) as exc:
        logger.error("hosted service not started: no instance slot (%s)", type(exc).__name__)
        print("FinHive hosted service could not start: no single-instance slot.", file=sys.stderr)
        return 1
    container = None
    try:
        container, recovery_pending = start_up()
        from finhive_app.api.app import create_embedded_app

        app = create_embedded_app(container, recovery_pending=recovery_pending, port=port)
        app = _guarded(app, container)
        logger.info("hosted service listening on port %s", port)
        run(app, port)
    except StartupError as exc:
        print(f"FinHive hosted service could not start: {exc}.", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - the type only, never the message (rule 9)
        logger.error("hosted service failed (%s)", type(exc).__name__)
        print(f"FinHive hosted service failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    finally:
        if container is not None:
            container.shutdown()  # the metrics writer first, then the engine
        single_instance.release_for_process()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
