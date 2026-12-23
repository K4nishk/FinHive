"""T10 (H-Q33's lane HFIX2): cost and abuse limits of the hosted API.

A loop or an attacker can send huge bodies, or hold requests open, so Cloud Run scales out and
the OpenRouter credit goes. The hosted API refuses a body above its cap (413) and ends a request
that runs past `FINHIVE_REQUEST_TIMEOUT_SECONDS` (504, default 120 s; Cloud Run's own `--timeout`
is set above it so this one answers first). The daily model-call cap holds across processes
because it counts in the database (`tests/integration/test_spend_meter_on_postgres.py`).
Outside hosted mode neither limit is new: the body caps are as before and no time limit applies.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.api.middleware import MAX_BODY_BYTES

TIMEOUT_ENV = config.REQUEST_TIMEOUT_ENV


def slow_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/test-slow")
    async def slow() -> dict[str, str]:
        await asyncio.sleep(5)
        return {"done": "yes"}

    @router.get("/api/test-quick")
    async def quick() -> dict[str, str]:
        return {"done": "yes"}

    return router


@pytest.fixture
def client_for(monkeypatch):
    def build(*, hosted: bool, timeout: str | None = None, extra=()):
        monkeypatch.delenv(config.HOSTED_ENV, raising=False)
        monkeypatch.delenv(TIMEOUT_ENV, raising=False)
        if hosted:
            monkeypatch.setenv(config.HOSTED_ENV, "1")
            monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
        if timeout is not None:
            monkeypatch.setenv(TIMEOUT_ENV, timeout)
        return TestClient(
            create_app(extra_routers=(*service_routers(), *extra)),
            raise_server_exceptions=False,
        )

    return build


# -- the time limit ----------------------------------------------------------------------------


def test_the_hosted_request_time_limit_defaults_to_120_seconds_and_is_off_elsewhere() -> None:
    assert config.request_timeout_seconds({config.HOSTED_ENV: "1"}) == 120.0
    assert config.request_timeout_seconds({}) is None
    assert config.request_timeout_seconds({TIMEOUT_ENV: "5"}) is None  # not hosted: no limit


@pytest.mark.parametrize("raw", ["", "abc", "0", "-3", "nan", "inf", "100000"])
def test_a_bad_time_limit_setting_falls_back_to_the_default(raw: str) -> None:
    env = {config.HOSTED_ENV: "1", TIMEOUT_ENV: raw}
    assert config.request_timeout_seconds(env) == 120.0


def test_a_good_time_limit_setting_is_used() -> None:
    assert config.request_timeout_seconds({config.HOSTED_ENV: "1", TIMEOUT_ENV: "45.5"}) == 45.5


def test_a_hosted_request_past_the_time_limit_gets_504(client_for) -> None:
    client = client_for(hosted=True, timeout="0.2", extra=(slow_router(),))
    got = client.get("/api/test-slow")
    assert got.status_code == 504
    assert got.json()["code"] == "request_timeout"
    assert got.headers["x-content-type-options"] == "nosniff"  # the same headers as any answer


def test_a_hosted_request_inside_the_time_limit_is_untouched(client_for) -> None:
    client = client_for(hosted=True, timeout="5", extra=(slow_router(),))
    assert client.get("/api/test-quick").status_code == 200


def test_outside_hosted_mode_no_time_limit_applies(client_for) -> None:
    client = client_for(hosted=False, timeout="0.2", extra=(slow_router(),))
    assert client.get("/api/test-quick").status_code == 200  # the limit would not touch this one
    from loan_manager.api.middleware import ApiPlatformMiddleware

    assert ApiPlatformMiddleware(lambda *a: None)._timeout is None


# -- the body limit ----------------------------------------------------------------------------


def test_a_hosted_oversized_body_gets_413(client_for) -> None:
    client = client_for(hosted=True)
    got = client.post("/api/securities/search", content=b"x" * (MAX_BODY_BYTES + 1))
    assert got.status_code == 413
    assert got.json()["code"] == "payload_too_large"


def test_a_hosted_streamed_oversized_body_gets_413(client_for) -> None:
    client = client_for(hosted=True)

    def chunks():
        for _ in range(MAX_BODY_BYTES // 1024 + 2):
            yield b"x" * 1024

    got = client.post("/api/securities/search", content=chunks())
    assert got.status_code == 413


def test_a_hosted_get_that_carries_an_oversized_body_gets_413(client_for) -> None:
    client = client_for(hosted=True)
    got = client.request("GET", "/api/admin/health", content=b"x" * (MAX_BODY_BYTES + 1))
    assert got.status_code == 413


def test_a_hosted_get_with_a_small_body_or_none_is_untouched(client_for) -> None:
    client = client_for(hosted=True)
    assert client.get("/api/admin/health").status_code != 413
    assert client.request("GET", "/api/admin/health", content=b"{}").status_code != 413


# -- the 504 ends the answer, not a sync route's work (C2 review S2) ----------------------------


def test_a_sync_route_runs_on_after_the_504_so_the_work_is_bounded_at_its_source(
    client_for,
) -> None:
    """DOCUMENTED BEHAVIOUR, asserted so nobody assumes the work was cancelled: the timeout
    answers 504 on time, but a sync `def` route runs on a worker thread that cancellation cannot
    stop, so its side effect still lands afterwards. That is why the model call, the agent turn
    and the database statement carry limits of their own (`tests/unit/test_hosted_work_limits.py`)
    and why a write that may have landed is protected by `If-Match`, not by this timeout."""
    import threading
    import time

    began = threading.Event()
    finished = threading.Event()
    router = APIRouter()

    @router.get("/api/test-sync-warm")
    def sync_warm() -> dict[str, str]:  # the same kind of route, answered at once
        return {"warm": "yes"}

    @router.get("/api/test-sync-slow")
    def sync_slow() -> dict[str, str]:  # a sync def: AnyIO's worker thread
        began.set()
        time.sleep(2.5)
        finished.set()  # the "commit" after the deadline
        return {"done": "yes"}

    # A route that has not reached its worker thread when the limit fires never runs at all
    # (PR #160 CI, 3.12: "never reached its worker thread", on a cold start). So one quick sync
    # call first starts the app and a worker thread, and the limit leaves room for a busy runner.
    client = client_for(hosted=True, timeout="1.0", extra=(router,))
    assert client.get("/api/test-sync-warm").status_code == 200
    started = time.monotonic()
    got = client.get("/api/test-sync-slow")
    answered_after = time.monotonic() - started
    assert got.status_code == 504 and answered_after < 2.2  # the answer came at the limit
    assert began.is_set(), "the route never reached its worker thread before the limit"
    assert not finished.is_set()  # the work had not ended when the client was answered
    assert finished.wait(5), "the route began but did not finish within 5 s of the 504"
