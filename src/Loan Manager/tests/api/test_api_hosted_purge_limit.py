"""Lane HFIX-FU, item 2 (hfix1 S3): the scheduler does not share the public rate-limit bucket.

In hosted mode the purge route leaves its rate limit to the route itself: a call whose OIDC token
is accepted is never counted, a call whose token is not accepted is counted in the shared bucket
of its client address (so anonymous floods still meet 429). The limit is lowered to 3.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import lifecycle, middleware, purge_endpoint
from loan_manager.api.app import create_app

AUDIENCE = "https://finhive-api-abc123-uc.a.run.app"
CALLER = "scheduler@finhive-prod.iam.gserviceaccount.com"
PATH = purge_endpoint.PURGE_PATH
LIMIT = 3


def _probe_router() -> APIRouter:
    router = APIRouter(prefix="/api/_probe")

    @router.post("/write")
    def write() -> dict:
        return {}

    return router


def _good(token, audience):
    if token != "good":  # noqa: S105 - a fake token in a test
        raise ValueError("no")
    return {"email": CALLER, "email_verified": True}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(middleware, "MAX_BODY_REQUESTS", LIMIT)
    monkeypatch.setattr(lifecycle, "purge_expired_or_raise", lambda container: 2)
    for name in (config.HOSTED_ENV, config.PROXY_KEY_ENV, config.PURGE_AUDIENCE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
    monkeypatch.setenv(config.PURGE_AUDIENCE_ENV, AUDIENCE)
    monkeypatch.setenv(config.PURGE_CALLER_ENV, CALLER)
    app = create_app(SimpleNamespace(), extra_routers=(_probe_router(),))
    app.state.oidc_verifier = _good
    return TestClient(app)


def _anonymous(client: TestClient) -> int:
    return client.post(PATH).status_code


def _verified(client: TestClient) -> int:
    return client.post(PATH, headers={"Authorization": "Bearer good"}).status_code


def test_a_flood_of_anonymous_calls_does_not_make_the_verified_purge_get_429(client):
    codes = [_anonymous(client) for _ in range(LIMIT * 3)]
    assert codes[-1] == 429
    assert _verified(client) == 200


def test_a_flood_on_another_route_does_not_make_the_verified_purge_get_429(client):
    for _ in range(LIMIT + 2):
        client.post("/api/_probe/write")
    assert client.post("/api/_probe/write").status_code == 429
    assert _verified(client) == 200


def test_anonymous_calls_to_the_purge_route_are_still_limited(client):
    codes = [_anonymous(client) for _ in range(LIMIT + 1)]
    assert codes == [401, 401, 401, 429]


def test_a_bad_token_is_counted_like_an_anonymous_call(client):
    bad = {"Authorization": "Bearer nope"}
    codes = [client.post(PATH, headers=bad).status_code for _ in range(LIMIT + 1)]
    assert codes == [401, 401, 401, 429]


def test_verified_calls_are_never_counted(client):
    assert [_verified(client) for _ in range(LIMIT * 4)] == [200] * (LIMIT * 4)
    assert _anonymous(client) == 401  # and they filled nothing for the anonymous bucket


def test_the_exempt_path_is_the_purge_route():
    assert sorted(middleware.COUNTED_BY_ROUTE) == [purge_endpoint.PURGE_PATH]
