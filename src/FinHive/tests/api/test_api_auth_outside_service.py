"""Sign-in and refresh when an OUTSIDE service checks the password (Q230, rule 12)."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from finhive_app.api.app import create_app, service_routers
from finhive_app.api.routers import auth as auth_routes
from finhive_app.api.routers.auth import MAX_REFUSED_REFRESHES, REFRESH_COOKIE
from finhive_app.application.interfaces.identity import (
    InvalidCredentialsError,
    InvalidTokenError,
    SessionTokens,
    SignInServiceError,
)
from finhive_app.infrastructure.auth.throttle import (
    ACCOUNT_CEILING,
    MAX_FAILURES,
    SignInThrottle,
)

COOKIE = {"X-FinHive-Session": "cookie"}
BODY = {"email": "a@b.test", "password": "made-up"}


class _Provider:
    def __init__(self, name: str) -> None:
        self.name = name
        self.answer: object = SessionTokens("A", "R2", 4_102_444_800)
        self.calls = 0

    def _give(self, *_args):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    sign_in = refresh = sign_out = _give


def _client(name: str = "supabase") -> tuple[TestClient, _Provider]:
    provider = _Provider(name)
    container = SimpleNamespace(
        identity_provider=lambda: provider, memberships=lambda: None, password_service=lambda: None
    )
    client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )
    return client, provider


def _refresh(client: TestClient, cookie: bool = True):
    if cookie:
        headers = {**COOKIE, "Cookie": f"{REFRESH_COOKIE}=R1"}
        return client.post("/api/auth/refresh", headers=headers)
    return client.post("/api/auth/refresh", json={"refresh_token": "R1"})


def test_an_outage_at_sign_in_is_503_and_no_wrong_try():
    client, provider = _client()
    provider.answer = SignInServiceError("down")
    for _ in range(MAX_FAILURES + 2):
        answer = client.post("/api/auth/token", json=BODY)
        assert answer.status_code == 503 and answer.json()["code"] == "signin_unavailable"
    provider.answer = InvalidCredentialsError("no")
    assert client.post("/api/auth/token", json=BODY).status_code == 401


@pytest.mark.parametrize("cookie", [True, False])
def test_an_outage_at_refresh_is_503_keeps_the_cookie_and_is_not_counted(cookie):
    client, provider = _client()
    provider.answer = SignInServiceError("down")
    for _ in range(MAX_REFUSED_REFRESHES + 2):
        answer = _refresh(client, cookie)
        assert answer.status_code == 503 and answer.json()["code"] == "signin_unavailable"
        assert "set-cookie" not in answer.headers


@pytest.mark.parametrize("cookie", [True, False])
def test_refused_refreshes_stop_before_they_reach_the_service(cookie):
    client, provider = _client()
    assert _refresh(client, cookie).status_code == 200
    provider.answer = InvalidTokenError("no")
    for _ in range(MAX_REFUSED_REFRESHES):
        assert _refresh(client, cookie).status_code == 401
    reached = provider.calls
    stopped = _refresh(client, cookie)
    assert stopped.status_code == 429 and int(stopped.headers["retry-after"]) > 0
    assert "set-cookie" not in stopped.headers  # the session may be good: try again later
    assert provider.calls == reached
    # The sign-in limit is another count.
    provider.answer = SessionTokens("A", "R2", 4_102_444_800)
    assert client.post("/api/auth/token", json=BODY).status_code == 200


def test_a_refresh_that_works_neither_counts_nor_clears_the_count():
    client, provider = _client()
    refused, works = InvalidTokenError("no"), provider.answer
    for _ in range(MAX_REFUSED_REFRESHES):
        provider.answer = works
        assert _refresh(client).status_code == 200
        provider.answer = refused
        assert _refresh(client).status_code == 401
    assert _refresh(client).status_code == 429


def test_the_apps_own_sign_in_is_not_limited_here():
    client, provider = _client("local")
    provider.answer = InvalidTokenError("no")
    for _ in range(MAX_REFUSED_REFRESHES + 2):
        assert _refresh(client).status_code == 401


@pytest.mark.parametrize("cookie", [True, False])
def test_sign_outs_cannot_use_up_the_services_limit_and_always_look_done(cookie):
    client, provider = _client()
    for _ in range(MAX_REFUSED_REFRESHES + 3):
        if cookie:
            headers = {**COOKIE, "Cookie": f"{REFRESH_COOKIE}=R1"}
            answer = client.post("/api/auth/sign-out", headers=headers)
            assert REFRESH_COOKIE in answer.headers["set-cookie"]  # cleared, also past the limit
        else:
            answer = client.post("/api/auth/sign-out", json={"refresh_token": "junk"})
        assert answer.status_code == 204
    assert provider.calls == MAX_REFUSED_REFRESHES
    assert _refresh(client, cookie).status_code == 200  # another count


@pytest.mark.parametrize(("name", "status"), [("supabase", 200), ("local", 429)])
def test_an_outside_check_does_not_wait_for_the_two_argon2_slots(name, status, monkeypatch):
    monkeypatch.setattr(auth_routes, "_VERIFY_SLOTS", threading.BoundedSemaphore(1))
    auth_routes._VERIFY_SLOTS.acquire()
    client, _provider = _client(name)
    assert client.post("/api/auth/token", json=BODY).status_code == status


def test_a_locked_address_that_hammers_does_not_keep_the_owner_out():
    """Past the account's ceiling one attempt a second goes in. A locked-out address used to take
    that place each time, so the owner's right password got 429 for as long as it went on."""
    client, provider = _client()
    clock = [1000.0]
    client.app.state.sign_in_throttle = throttle = SignInThrottle(
        per_client_accounts=True, now=lambda: clock[0]
    )
    for n in range(ACCOUNT_CEILING):
        throttle.begin(f"198.51.100.{n // MAX_FAILURES}", BODY["email"])
    attacker = TestClient(client.app, client=("198.51.100.0", 1))
    owner = TestClient(client.app, client=("203.0.113.9", 1))
    clock[0] += 1
    assert attacker.post("/api/auth/token", json=BODY).status_code == 429
    assert provider.calls == 0
    assert owner.post("/api/auth/token", json=BODY).status_code == 200
