"""What the web service shows while the key is not where it should be (lane KEY; Q212 to Q214).

`KeyGateApp` is the one ASGI app `web_service` serves. It holds one of two inner apps:

- **locked**: a place is saved and the key is not there (or does not read the ledger). No ledger
  is opened and no job runs. The built web app is served, with `GET /api/key/state` and
  `POST /api/key/look-again`; every other path under `/api` answers 423. When the key is back,
  "Look again" opens the ledger and swaps the full app in, without a restart.
- **full**: the app `create_embedded_app` builds. While the key still has to be given a place
  (`setup`), a signed-in request answers 423 except for what that step needs. A request with no
  bearer token passes through: the data routes refuse it anyway, and signing in (or making the
  first account) must work.

After the start the key stays in memory: the drive may be taken out. A lock (Q243, Q245) takes it
out of memory again: the Lock button, 15 minutes with nobody at the page, or the owner's Lock down.
The full app is dropped and the locked one is served; `lock_state` says what opens it again. Python
cannot overwrite the key's old bytes in memory: the lock drops every reference to them.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from finhive_app import config
from finhive_app.api.errors import install_error_handlers, problem_response
from finhive_app.api.host_guard import LoopbackHostGuard
from finhive_app.api.middleware import SECURITY_HEADERS, ApiPlatformMiddleware
from finhive_app.api.routers.auth import (
    _VERIFY_SLOTS,
    BUSY_RETRY_AFTER_S,
    SessionMode,
    _cross_site,
    _too_many,
    sign_in_throttle,
    throttle_client,
    wants_cookie,
)
from finhive_app.api.routers.key import (
    KeyPlace,
    KeyPlaces,
    KeyStateResponse,
    gate_of,
    move_refused,
    open_state,
    place_refused,
)
from finhive_app.api.static_web import StaticWebMiddleware, is_api_path
from finhive_app.infrastructure.security import (
    key_custody,
    key_location,
    key_log,
    key_move,
    key_places,
    lock_state,
)
from finhive_app.infrastructure.security.key_provider import set_active_key_ring

logger = logging.getLogger(__name__)

_ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]

# What a signed-in person may call while the key has no place yet. Exact method and path.
_SETUP_ROUTES = frozenset(
    {
        ("GET", "/api/me"),
        ("GET", "/api/admin/health"),
        ("GET", "/api/account"),
        ("GET", "/api/account/key"),
        ("GET", "/api/key"),
        ("POST", "/api/account/key/backup"),
    }
)
_SETUP_PREFIXES = ("/api/auth/", "/api/key/")
# The throttle counts restore attempts as it counts sign-ins: 5 failures, then 15 minutes.
_RESTORE_ACCOUNT = "restore-on-the-locked-screen"

IDLE_SECONDS = 15 * 60  # Q243
_IDLE_CHECK_SECONDS = 15.0
_DRIVE_CHECK_SECONDS = 1.0
_DRAIN_SECONDS = 20.0  # how long a lock waits for requests that are still being answered


def _locked_problem() -> JSONResponse:
    return problem_response(423, "key_locked", "FinHive is locked: its key is not there")


def not_from_this_page(request: Request, session_mode: str | None) -> JSONResponse | None:
    """403 for a state change that did not come from FinHive's own page. The key routes of a
    locked FinHive take no sign-in, so the custom header (which another site cannot send
    without a preflight this API never grants) and the Origin check stand in front of them."""
    if not wants_cookie(session_mode):
        return problem_response(403, "cross_site_refused", "Cross-site request refused")
    return _cross_site(request)


locked_router = APIRouter(prefix="/api/key")


def _locked_state(gate: KeyGateApp) -> KeyStateResponse:
    if not gate.locked:
        return open_state(gate)
    lock = gate.lock_state
    return KeyStateResponse(
        state="locked",
        reason=gate.problem,
        saved_place=key_custody.saved_place(),
        locked_by=lock.reason,
        key_there=key_custody.key_is_there() if lock.reason else None,
        needs_sign_in=lock.needs_sign_in,
        replug_opens=lock.reason is not None and not lock.always_signs_in,
    )


@locked_router.get("/state", response_model=KeyStateResponse)
def read_locked_state(request: Request) -> KeyStateResponse:
    return _locked_state(gate_of(request))


class RestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    backup: str = Field(min_length=1, max_length=12_000, description="The backup file's text")
    words: str = Field(min_length=1, max_length=200)
    folder: str = Field(min_length=1, max_length=1000, description="The key's new place")


@locked_router.get("/restore/places", response_model=KeyPlaces)
def restore_places(
    request: Request, session_mode: SessionMode = None
) -> KeyPlaces | JSONResponse:
    if (refusal := not_from_this_page(request, session_mode)) is not None:
        return refusal
    if not gate_of(request).locked:
        return _not_locked()
    return KeyPlaces(places=[KeyPlace(**asdict(p)) for p in key_places.list_places()])


def _not_locked() -> JSONResponse:
    return problem_response(409, "not_locked", "FinHive is open: the owner moves the key")


def _restore(body: RestoreRequest) -> JSONResponse | None:
    """The restore itself: None when the key is at its new place."""
    if key_location.is_network_or_device(body.folder):  # nobody is signed in here
        return place_refused(key_location.PlaceRefused("not_a_folder_path"))
    try:
        key_move.restore(
            backup_text=body.backup,
            words=body.words,
            folder=body.folder,
            check_folder=key_location.check_new_place,
            location_file=config.key_location_file(),
            dbs=[config.DB_PATH],
            key_file=config.KEY_FILE,
        )
    except key_location.PlaceRefused as refused:
        return place_refused(refused)
    except key_move.MoveRefused as refused:
        logger.warning("key restore refused (%s)", refused.code)
        return move_refused(refused.code)
    key_log.record(config.KEY_FILE.parent, "restored", None)
    return None


def _restore_throttled(request: Request, body: RestoreRequest) -> JSONResponse | None:
    if not _VERIFY_SLOTS.acquire(blocking=False):  # opening a backup costs one argon2 run
        return _too_many(BUSY_RETRY_AFTER_S)
    try:
        throttle = sign_in_throttle(request)
        client = throttle_client(request)
        wait, stamp = throttle.begin(client, _RESTORE_ACCOUNT)
        if stamp is None:
            logger.warning("key restore locked out")
            return _too_many(wait or BUSY_RETRY_AFTER_S)
        try:
            refusal = _restore(body)
        except BaseException:
            throttle.abandon(client, _RESTORE_ACCOUNT, stamp)
            raise
        if refusal is None:
            throttle.succeed(client, _RESTORE_ACCOUNT, stamp)
        elif refusal.status_code >= 500:
            throttle.abandon(client, _RESTORE_ACCOUNT, stamp)
        return refusal
    finally:
        _VERIFY_SLOTS.release()


@locked_router.post("/restore", response_model=KeyStateResponse)
async def restore_key(
    body: RestoreRequest, request: Request, session_mode: SessionMode = None
) -> KeyStateResponse | JSONResponse:
    if (refusal := not_from_this_page(request, session_mode)) is not None:
        return refusal
    gate = gate_of(request)
    async with gate.restoring:
        if not gate.locked:
            return _not_locked()
        if (refusal := await asyncio.to_thread(_restore_throttled, request, body)) is not None:
            return refusal
        await gate.look_again()
    return await asyncio.to_thread(_locked_state, gate)


@locked_router.post("/look-again", response_model=KeyStateResponse)
async def look_again(
    request: Request, session_mode: SessionMode = None
) -> KeyStateResponse | JSONResponse:
    if (refusal := not_from_this_page(request, session_mode)) is not None:
        return refusal
    gate = gate_of(request)
    await gate.look_again()
    return await asyncio.to_thread(_locked_state, gate)


def locked_app(gate: KeyGateApp, *, web_dist: Path | None = None) -> FastAPI:
    app = FastAPI(
        openapi_url=None, docs_url=None, redoc_url=None, swagger_ui_oauth2_redirect_url=None
    )
    app.state.key_gate = gate
    app.state.metrics = None
    install_error_handlers(app)
    app.add_middleware(ApiPlatformMiddleware)
    app.include_router(locked_router)

    def everything_else() -> JSONResponse:
        return _locked_problem()

    for path in ("/api", "/api/{rest:path}"):
        app.add_api_route(path, everything_else, methods=_ALL_METHODS, include_in_schema=False)
    app.add_middleware(StaticWebMiddleware, dist=web_dist)
    return app


class KeyGateApp:
    def __init__(
        self,
        *,
        open_ledger: Callable[[], tuple[Any, bool]],
        port: int,
        web_dist: Path | None = None,
    ) -> None:
        """`open_ledger` is the service's headless start (`web_service.start_up`): it returns the
        Container and whether an approval-recovery file was waiting, or raises `StartupError`."""
        self._open_ledger = open_ledger
        self._port = port
        self._web_dist = web_dist
        self.container: Any = None
        self.problem: str | None = None
        self._full: FastAPI | None = None
        self._locked: FastAPI | None = None
        self._lifespan: Any = None
        self._serving = False
        self._unlocking = asyncio.Lock()
        self.restoring = asyncio.Lock()  # one restore at a time, so one new copy of the key
        self.lock_state = lock_state.LockState(config.KEY_FILE.parent)
        self._answering = 0  # requests inside the full app now
        self._last_active = (time.monotonic(), time.time())
        self._jobs: set[asyncio.Task[None]] = set()
        self._guarded = LoopbackHostGuard(self._route, port=port)

    @property
    def locked(self) -> bool:
        return self._full is None

    def start(self) -> None:
        """Before serving: open the ledger when the key is where it should be, else stay locked
        without touching it."""
        self.problem = key_custody.saved_key_problem()
        if self.problem is None:
            self._full = self._open()
            self.lock_state.opened()
            self.active()
        else:
            if self.lock_state.reason is not None:
                self.lock_state.drive_was_out = True  # it is out now
            logger.warning("web service: locked (%s)", self.problem)
            self._locked = locked_app(self, web_dist=self._web_dist)

    def _open(self) -> FastAPI:
        from finhive_app.api.app import create_embedded_app

        container, recovery_pending = self._open_ledger()
        try:
            app = create_embedded_app(
                container,
                recovery_pending=recovery_pending,
                port=self._port,
                web_dist=self._web_dist,
            )
        except BaseException:
            container.shutdown()
            raise
        try:
            if self.lock_state.needs_sign_in:
                # Before anybody is answered. A failure keeps FinHive locked.
                container.identity_provider().rotate_signing_key()
        except BaseException:
            container.shutdown()
            raise
        app.state.key_gate = self
        self.container = container
        return app

    # ---- the lock (Q243, Q245) ----------------------------------------------------------------

    def can_lock(self) -> bool:
        """Only a key that can be read again may be forgotten, and only FinHive's own sign-in can
        be asked for afterwards."""
        container = self.container
        if self._full is None or container is None or not key_custody.place_in_use():
            return False
        return getattr(container.identity_provider(), "name", "local") == "local"

    def active(self) -> None:
        """Somebody is at the page: the 15 minutes start again."""
        self._last_active = (time.monotonic(), time.time())

    def idle_seconds(self) -> float:
        """By the clock that went further: one of them stops while the PC sleeps."""
        steady, wall = self._last_active
        return max(time.monotonic() - steady, time.time() - wall)

    def lock(self, reason: str) -> bool:
        """Lock now. Called on the event loop. From here on every request answers 423; the ledger
        is closed and the key forgotten as soon as the requests under way have ended (the one that
        asked for the lock is among them)."""
        full, container = self._full, self.container
        if full is None:
            return False
        self._full = self.container = None
        self.problem = None
        if self._locked is None:
            self._locked = locked_app(self, web_dist=self._web_dist)
        self.lock_state.locked(reason)
        logger.warning("web service: locked (%s)", reason)
        self._start_job(self._forget(full, container))
        self._start_job(self._watch_the_drive())
        return True

    def _start_job(self, work: Any) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)

    async def _forget(self, full: FastAPI, container: Any) -> None:
        async with self._unlocking:  # an unlock waits until this ledger is closed
            deadline = time.monotonic() + _DRAIN_SECONDS
            while self._answering and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            entered, self._lifespan = self._lifespan, None
            if entered is not None:
                with contextlib.suppress(Exception):
                    await entered.__aexit__(None, None, None)
            await asyncio.to_thread(container.shutdown)
            set_active_key_ring(None)
            container.forget_keys()
            full.state._state.clear()
            gc.collect()
            logger.warning("web service: the key is out of memory")

    async def _watch_the_drive(self) -> None:
        """While locked by a person or by time: was the key drive taken out?"""
        while self.locked and not self.lock_state.drive_was_out:
            if not await asyncio.to_thread(key_custody.key_is_there):
                self.lock_state.drive_was_out = True
                return
            await asyncio.sleep(_DRIVE_CHECK_SECONDS)

    async def _lock_when_idle(self) -> None:
        while True:
            await asyncio.sleep(_IDLE_CHECK_SECONDS)
            self.lock_if_idle()

    def lock_if_idle(self) -> bool:
        if self._answering or self.idle_seconds() < IDLE_SECONDS or not self.can_lock():
            return False
        return self.lock(lock_state.IDLE)

    async def look_again(self) -> None:
        """Open the ledger if the key is back. One at a time; a no-op once open."""
        async with self._unlocking:
            if self._full is not None:
                return
            self.problem = await asyncio.to_thread(key_custody.saved_key_problem)
            if self.problem is not None:
                return
            try:
                app = await asyncio.to_thread(self._open)
                if self._serving:
                    await self._enter(app)
            except Exception as exc:  # noqa: BLE001 - stays locked; the type only is logged
                logger.error("web service: unlock failed (%s)", type(exc).__name__)
                self.problem = "start_failed"
                self.close()  # nothing half-open stays behind for the next try
                return
            self.lock_state.opened()
            self.active()
            self._full = app
            logger.warning("web service: unlocked")

    def setup_required(self) -> bool:
        if self.container is None or not key_custody.setup_required():
            return False
        # The move asks for the owner's password, which only the app's own sign-in can check.
        return getattr(self.container.identity_provider(), "name", "local") == "local"

    def close(self) -> None:
        """After the server has stopped."""
        container, self.container = self.container, None
        if container is not None:
            container.shutdown()

    # ---- ASGI ---------------------------------------------------------------------------------

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self._run_lifespan(receive, send)
            return
        await self._guarded(scope, receive, send)

    async def _route(self, scope: Any, receive: Any, send: Any) -> None:
        full = self._full
        if full is None:
            await self._locked(scope, receive, send)
            return
        if self._held_for_setup(scope):
            refusal = problem_response(
                423,
                "key_setup_required",
                "Give the key a place before you use FinHive",
                headers=dict(SECURITY_HEADERS),
            )
            await refusal(scope, receive, send)
            return
        self._answering += 1
        try:
            await full(scope, receive, self._sees_a_sign_in(scope, send))
        finally:
            self._answering -= 1

    def _sees_a_sign_in(self, scope: Any, send: Any) -> Any:
        if (scope.get("method"), scope.get("path")) != ("POST", "/api/auth/token"):
            return send

        async def watched(message: Any) -> None:
            if message["type"] == "http.response.start" and message["status"] == 200:
                self.lock_state.signed_in()
                self.active()
            await send(message)

        return watched

    def _held_for_setup(self, scope: Any) -> bool:
        path = str(scope.get("path", ""))
        if scope["type"] != "http" or not is_api_path(path):
            return False
        if not any(name.lower() == b"authorization" for name, _ in scope.get("headers", ())):
            return False
        if (scope.get("method"), path) in _SETUP_ROUTES or path.startswith(_SETUP_PREFIXES):
            return False
        return self.setup_required()

    async def _enter(self, app: FastAPI) -> None:
        """The full app's own start-up (the expiry purge and its timer)."""
        self._lifespan = app.router.lifespan_context(app)
        await self._lifespan.__aenter__()

    async def _stop_jobs(self) -> None:
        async with self._unlocking:  # a lock that is closing the ledger finishes first
            jobs = list(self._jobs)
            for job in jobs:
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    async def _run_lifespan(self, receive: Any, send: Any) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    self._serving = True
                    if self._full is not None:
                        await self._enter(self._full)
                    self._start_job(self._lock_when_idle())
                except Exception as exc:  # noqa: BLE001 - the server does not serve
                    await send({"type": "lifespan.startup.failed", "message": type(exc).__name__})
                    return
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await self._stop_jobs()
                entered, self._lifespan = self._lifespan, None
                if entered is not None:
                    await entered.__aexit__(None, None, None)
                await send({"type": "lifespan.shutdown.complete"})
                return
