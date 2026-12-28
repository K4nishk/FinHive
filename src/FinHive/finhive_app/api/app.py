"""The FastAPI service: `uvicorn finhive_app.api.app:app --host 127.0.0.1 --port 8765`.

Wave 0 fixed the shape (contracts/api_app.py); wave 2 lane P (KCH-102, KCH-120) made it a
service that starts, refuses bad input safely and measures itself:

- `app` is a module-level object. Importing this module opens no ledger, reads no key and
  touches no disk; the Container and the services are built in the lifespan (`lifecycle.py`),
  which upgrades the ledger first and stops start-up if that fails.
- Errors are problem+json (`errors.py`); headers, unhandled errors and per-endpoint metrics
  come from one middleware (`middleware.py`); list paging uses `paging.CursorCodec`.
- Routers: a module `finhive_app/api/routers/<service>.py` exports `router`; the lane adds one
  import and one line to `service_routers()` below, and `app` serves it.

The API is a presentation layer. A route parses the request, calls a use
case that already exists, and maps its DTO to a response model. No business rule lives in a
route. Conventions: wave-0/API_CONVENTIONS.md.

Hosted phase (later): a Vercel Python entry point, api/index.py, re-exports `app`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from pydantic import BaseModel, Field

from finhive_app.api.deps import (
    BookkeeperDep,
    ContainerDep,
    CursorsDep,
    OwnerDep,
    PrincipalDep,
    get_container,
    get_cursors,
    get_principal,
    require_role,
)
from finhive_app.api.errors import (
    InvalidCursorError,
    install_error_handlers,
    problem_response,
)
from finhive_app.api.host_guard import LoopbackHostGuard
from finhive_app.api.import_store import ImportStore
from finhive_app.api.ledger_revision import current_ledger_revision
from finhive_app.api.lifecycle import (
    PURGE_EVERY_SECONDS,
    StartupError,
    claim_process_slot,
    purge_expired,
    purge_on_timer,
    start_runtime,
    stop_runtime,
)
from finhive_app.api.middleware import ApiPlatformMiddleware
from finhive_app.api.models.common import (
    FieldProblem,
    HealthResponse,
    MeResponse,
    Page,
    Problem,
)
from finhive_app.api.paging import CursorCodec, RequestCursors
from finhive_app.api.purge_endpoint import GoogleOidcVerifier, build_purge_router
from finhive_app.api.routers import account as account_routes
from finhive_app.api.routers import agent as agent_routes
from finhive_app.api.routers import approvals as approvals_routes
from finhive_app.api.routers import auth as auth_routes
from finhive_app.api.routers import calculations as calculations_routes
from finhive_app.api.routers import deposits as deposits_routes
from finhive_app.api.routers import imports as imports_routes
from finhive_app.api.routers import key as key_routes
from finhive_app.api.routers import lookups as lookups_routes
from finhive_app.api.routers import people as people_routes
from finhive_app.api.routers import portfolio as portfolio_routes
from finhive_app.api.routers import preferences as preferences_routes
from finhive_app.api.routers import report_setups as report_setups_routes
from finhive_app.api.routers import reports as reports_routes
from finhive_app.api.routers import securities as securities_routes
from finhive_app.api.routers import security as security_routes
from finhive_app.api.static_web import StaticWebMiddleware
from finhive_app.config import hosted_allowed_hosts, hosted_mode, purge_settings
from finhive_app.housekeeping import DailyStatusRecompute

API_VERSION = "0.1.0"
LOCAL_HOST = "127.0.0.1"  # never 0.0.0.0 in the local phase
LOCAL_PORT = 8765

# One router per service. Wave 3 lanes each own exactly one of these files:
# finhive_app/api/routers/<name>.py, each exporting `router = APIRouter(...)`.
ROUTERS: dict[str, str] = {
    "identity": "/api/me",
    "auth": "/api/auth",
    "account": "/api/account",
    "key": "/api/key",
    "preferences": "/api/me/preferences",
    "securities": "/api/securities",
    "deposits": "/api/deposits",
    "lookups": "/api/lookups",
    "imports": "/api/imports",
    "people": "/api/people",
    "calculations": "/api/calculations",
    "reports": "/api/reports",
    "report_setups": "/api/report-setups",
    "security": "/api/security",
    "approvals": "/api/approvals",
    "portfolio": "/api/portfolio",
    "admin": "/api/admin",
    "agent": "/api/agent",
}

__all__ = [
    "API_VERSION",
    "LOCAL_HOST",
    "LOCAL_PORT",
    "ROUTERS",
    "BookkeeperDep",
    "ContainerDep",
    "CursorCodec",
    "CursorsDep",
    "RequestCursors",
    "FieldProblem",
    "HealthResponse",
    "InvalidCursorError",
    "MeResponse",
    "OwnerDep",
    "Page",
    "PrincipalDep",
    "Problem",
    "StartupError",
    "app",
    "create_app",
    "create_embedded_app",
    "service_routers",
    "get_container",
    "get_cursors",
    "get_principal",
    "problem_response",
    "require_role",
]


# --- routes ---------------------------------------------------------------------------

identity_router = APIRouter(prefix=ROUTERS["identity"], tags=["identity"])
admin_router = APIRouter(prefix=ROUTERS["admin"], tags=["admin"])

# Descriptions are ours, never `http.HTTPStatus` phrases: Python 3.13 renamed 422 from
# "Unprocessable Entity" to "Unprocessable Content", and FastAPI copies the phrase into the
# schema, so the committed snapshot would differ by Python version.
VALIDATION_FAILED = "Validation failed"
_AUTH_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": Problem, "description": "Not signed in"},
    403: {"model": Problem, "description": "Your role cannot do this"},
}


@identity_router.get("", response_model=MeResponse, responses=_AUTH_ERRORS)
def read_me(principal: PrincipalDep) -> MeResponse:
    return MeResponse(
        user_id=principal.user_id,
        org_id=principal.org_id,
        org_name=principal.org_name,
        role=principal.role,
        must_change=principal.must_change_password,
    )


@admin_router.get("/health", response_model=HealthResponse)
def read_health(request: Request) -> HealthResponse:
    """No sign-in needed: the desktop polls it to know the API is up."""
    # recovery_pending: the start-up check for an interrupted approval (approval_recovery.tmp)
    pending = bool(getattr(request.app.state, "recovery_pending", False))
    return HealthResponse(
        status="ok",
        version=API_VERSION,
        recovery_pending=pending,
        ledger_revision=current_ledger_revision(),
    )


class StatusRecomputeResponse(BaseModel):
    """How many securities changed. Never a name, a reference id or an amount."""

    changed: int = Field(ge=0)


@admin_router.post(
    "/statuses/recompute",
    response_model=StatusRecomputeResponse,
    responses=_AUTH_ERRORS,
)
def recompute_statuses(principal: OwnerDep, container: ContainerDep) -> StatusRecomputeResponse:
    """Recompute every active security's status from its dates (owner only, R3.7). Idempotent: a
    second call changes nothing and says 0. The changes go in one bulk UPDATE (R10.3)."""
    from finhive_app.application.use_cases.securities.recompute_statuses import (
        RecomputeAllStatuses,
    )

    changed = RecomputeAllStatuses(container.get_uow, clock=container.clock).execute()
    return StatusRecomputeResponse(changed=changed)


# --- the app ----------------------------------------------------------------------------


def service_routers() -> tuple[APIRouter, ...]:
    """The routers of the services behind `app`, in `ROUTERS` order. Wave 2b and 3 lanes add
    theirs here, one import and one line each: the router modules are listed in the code
    on purpose, so a file dropped into `routers/` is never served by accident (supply-chain
    rule: no dynamic imports)."""
    return (
        auth_routes.router,
        account_routes.router,
        # Lane KEY: where the key is kept. Not in hosted mode (its key is the environment's).
        *(() if hosted_mode() else (key_routes.router,)),
        securities_routes.router,
        deposits_routes.router,
        imports_routes.router,
        people_routes.router,
        lookups_routes.router,
        calculations_routes.router,
        reports_routes.router,
        report_setups_routes.router,
        security_routes.router,
        approvals_routes.router,
        portfolio_routes.router,
        preferences_routes.router,
        agent_routes.router,
    )


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start-up work, for an app that was given no Container. A Container passed to
    `create_app` is the caller's (a test's): it is used as it is.

    With no Container, this process's single-instance slot (Q160) is held first, unless
    `web_service.main` already holds it, and released at the end (review N1)."""
    owns_container = app.state.container is None
    claimed = claim_process_slot() if owns_container else False  # StartupError: nothing serves
    try:
        async with _serving(app, owns_container):
            yield
    finally:
        if claimed:
            from finhive_app.infrastructure import single_instance

            single_instance.release_for_process()


@asynccontextmanager
async def _serving(app: FastAPI, owns_container: bool) -> AsyncIterator[None]:
    if owns_container:
        app.state.container = start_runtime(app)  # raises StartupError: nothing serves
    purge_task = None
    every = app.state.purge_every
    if every is not None:
        # Expired reports go before the first request is served (the app may have been closed
        # when their time ran out), then about once an hour (lane DEL, Q122).
        container = app.state.container
        await asyncio.to_thread(purge_expired, container)
        # The same job keeps statuses right past midnight (Q208). Hosted stays as it was.
        daily = None if hosted_mode() else DailyStatusRecompute(container)

        def tick() -> None:
            purge_expired(container)
            if daily is not None:
                daily.run()

        purge_task = asyncio.create_task(purge_on_timer(tick, lambda: asyncio.sleep(every)))
    try:
        yield
    finally:
        if purge_task is not None:
            purge_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await purge_task
        if owns_container:
            container, app.state.container = app.state.container, None
            stop_runtime(app, container)


def create_app(
    container: Any = None,
    extra_routers: tuple[APIRouter, ...] = (),
    *,
    metrics: Any = None,
    cursor_key: bytes | None = None,
    docs: bool = True,
    purge_every: float | None = None,
) -> FastAPI:
    """Build the app. With no `container`, the lifespan builds the real one on start-up.
    `metrics` is the sink for per-request metrics (None: none recorded); the lifespan sets
    it from the real Container. `cursor_key` is for tests; by default a fresh key per app.
    `docs=False`, or hosted mode (threat T9), serves no `/api/docs` and no
    `/api/openapi.json` (the desktop's app: see
    `create_embedded_app`); the default keeps both, as before. `purge_every` (seconds) runs the
    report expiry purge at start-up and then on that period (lane DEL); None runs none, so a
    test's app deletes nothing it was not asked to."""
    docs = docs and not hosted_mode()  # hosted mode (T9): no public map of the API
    app = FastAPI(
        title="FinHive API",
        version=API_VERSION,
        openapi_url="/api/openapi.json" if docs else None,
        docs_url="/api/docs" if docs else None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,  # no /docs/oauth2-redirect outside /api
        lifespan=_lifespan,
        responses={422: {"model": Problem, "description": VALIDATION_FAILED}},
    )
    app.state.container = container
    app.state.metrics = metrics
    app.state.recovery_pending = False
    app.state.purge_every = purge_every
    app.state.cursor_codec = CursorCodec(cursor_key)
    app.state.import_store = ImportStore()  # previews waiting for a commit: memory only (W-I)
    app.state.pan_import_store = ImportStore()  # apart, so a PAN sheet cannot be committed as a list
    install_error_handlers(app)
    app.add_middleware(ApiPlatformMiddleware)
    if hosted_mode():
        # Behind the Pages Function the API sees plain http and its own host, so a slash
        # redirect would send the browser to `http://<cloud-run-host>/...`: off in hosted mode
        # (lane HFIX-FU, democloud N1). The web app never calls a path with a trailing slash.
        app.router.redirect_slashes = False
        # T1, also for the headless app (`uvicorn ...:app`, the container's): only the listed
        # Host names are answered. No list means no name is answered (fail closed); the desktop
        # never gets here. `create_embedded_app` adds the same guard again, harmlessly.
        app.add_middleware(LoopbackHostGuard, port=LOCAL_PORT, hosts=hosted_allowed_hosts())
    app.include_router(identity_router)
    app.include_router(admin_router)
    if hosted_mode():  # T6: only the hosted service has the purge route; the desktop has none
        app.state.oidc_verifier = GoogleOidcVerifier()
        app.include_router(build_purge_router(*purge_settings()))
    for router in extra_routers:
        app.include_router(router)
    return app


HOSTED_NO_HOSTS = (
    "hosted mode needs FINHIVE_ALLOWED_HOSTS: the host names this service answers to, "
    "separated by commas"
)


def create_embedded_app(
    container: Any,
    *,
    recovery_pending: bool = False,
    port: int | None = None,
    web_dist: Path | None = None,
) -> FastAPI:
    """The app the DESKTOP hosts (wave 4, Q84): built from the desktop's own Container, so there
    is one engine, one metrics writer and one spend meter. The lifespan does nothing, because
    the desktop has already upgraded the ledger, started the metrics and recomputed statuses
    (`main.py` steps 1 to 4): the API never upgrades it a second time.
    `recovery_pending` is the desktop's own start-up finding, for the health route.

    The objects the request threads share are built here, on the calling (Qt) thread
    (`Container.build_shared_objects`), and only requests whose Host is a loopback name for
    `port` (default `LOCAL_PORT`) are answered (`host_guard`).

    It also serves the built web app (wave 4b, Q95): every GET or HEAD outside `/api/` is answered
    from `web_dist` (default `FINHIVE_WEB_DIST`, else `web/dist` at the repository root), with the
    single-page fallback, a Content-Security-Policy on HTML, and a plain "not built" page when the
    folder holds no build (`static_web`). `create_app`, the headless `uvicorn` run, serves none."""
    # Hosted mode (T1): the Host names come from configuration, and none is a refusal to start.
    hosts = hosted_allowed_hosts()
    if hosts is not None and not hosts:
        raise StartupError(HOSTED_NO_HOSTS)
    container.build_shared_objects()
    # No Swagger page and no OpenAPI route here: the page loads script from a CDN with no
    # Content-Security-Policy, and it would share an origin with the session cookie (review S2).
    app = create_app(
        container,
        extra_routers=service_routers(),
        metrics=container.metrics_store(),
        docs=False,
        purge_every=PURGE_EVERY_SECONDS,  # the desktop's API hosts the expiry purge (Q122)
    )
    app.state.recovery_pending = recovery_pending
    app.add_middleware(StaticWebMiddleware, dist=web_dist)
    app.add_middleware(
        LoopbackHostGuard, port=LOCAL_PORT if port is None else port, hosts=hosts
    )
    return app


# `uvicorn finhive_app.api.app:app`. Built with no Container: importing this module opens
# nothing; the lifespan does the work.
app = create_app(extra_routers=service_routers(), purge_every=PURGE_EVERY_SECONDS)
