"""POST /api/auth/token, /refresh and /sign-out (wave 4, lane W-S; Q85, D-19 item 7).

Through the real Container, the real local provider and a throwaway ledger, driven by
TestClient. The web signs in here; the desktop never does.
"""

from __future__ import annotations

import logging
import secrets
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.container import Container
from loan_manager.infrastructure.auth import local_provider as lp
from loan_manager.infrastructure.auth.throttle import (
    CEILING_DELAY_SECONDS,
    MAX_FAILURES,
    WINDOW_SECONDS,
    SignInThrottle,
)
from loan_manager.infrastructure.database.session import DatabaseSession

EMAIL = "owner@finhive.local"
OTHER_EMAIL = "viewer@finhive.local"
TOKEN = "/api/auth/token"  # noqa: S105 - a URL path
REFRESH = "/api/auth/refresh"
SIGN_OUT = "/api/auth/sign-out"


class _Sink:
    """The metrics sink the middleware writes to: it keeps what it is given."""

    def __init__(self) -> None:
        self.keys: list[str] = []

    def record_use_case(self, key, duration_ms, outcome, error_type) -> None:
        self.keys.append(key)


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    provider = container.identity_provider()
    clock = SimpleNamespace(offset=0)
    provider._now = lambda: time.time() + clock.offset
    passwords = {EMAIL: secrets.token_urlsafe(16), OTHER_EMAIL: secrets.token_urlsafe(16)}
    for email, role in ((EMAIL, Role.OWNER), (OTHER_EMAIL, Role.VIEWER)):
        user_id = provider.add_account(email, passwords[email])
        container.memberships().add(Membership(user_id, "org-1", "Test Org", role, True))
    sink = _Sink()
    app = create_app(container, extra_routers=service_routers(), metrics=sink)

    def client(host: str = "10.0.0.1") -> TestClient:
        return TestClient(app, raise_server_exceptions=False, client=(host, 50000))

    yield SimpleNamespace(
        container=container,
        provider=provider,
        clock=clock,
        passwords=passwords,
        app=app,
        client=client,
        sink=sink,
    )
    container.shutdown()


def _sign_in(client: TestClient, email: str, password: str):
    return client.post(TOKEN, json={"email": email, "password": password})


def _wrong(stack) -> str:
    return stack.passwords[EMAIL] + "x"


# --- POST /api/auth/token ----------------------------------------------------------------


def test_sign_in_returns_the_four_token_fields_and_the_access_token_works(stack):
    client = stack.client()
    got = _sign_in(client, EMAIL, stack.passwords[EMAIL])
    assert got.status_code == 200
    body = got.json()
    assert set(body) == {"access_token", "refresh_token", "expires_in", "token_type"}
    assert body["token_type"] == "bearer"  # noqa: S105
    assert 3500 < body["expires_in"] <= 60 * 60
    me = client.get("/api/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200 and me.json()["role"] == "owner"


def test_an_email_in_any_case_with_spaces_signs_in(stack):
    got = _sign_in(stack.client(), f"  {EMAIL.upper()} ", stack.passwords[EMAIL])
    assert got.status_code == 200


def test_a_wrong_email_and_a_wrong_password_get_the_same_401(stack):
    client = stack.client()
    unknown = _sign_in(client, "nobody@finhive.local", stack.passwords[EMAIL])
    wrong = _sign_in(client, EMAIL, _wrong(stack))
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json() == wrong.json()
    assert unknown.json()["code"] == "invalid_credentials"
    assert unknown.headers["content-type"] == wrong.headers["content-type"]
    for got, email, password in (
        (unknown, "nobody@finhive.local", stack.passwords[EMAIL]),
        (wrong, EMAIL, _wrong(stack)),
    ):
        assert email not in got.text and password not in got.text


def test_an_unknown_email_runs_the_same_two_argon2_verifies_as_a_known_one(stack, monkeypatch):
    """Lane W-ACCT: a failed sign-in always makes two checks (the second against the dummy hash
    when nothing is pending), so the time says neither that the email exists nor that it has a
    pending password (Q136)."""
    calls: list[str] = []
    real = lp._hasher

    class Spy:
        def verify(self, hash_, password):
            calls.append(hash_)
            return real.verify(hash_, password)

    monkeypatch.setattr(lp, "_hasher", Spy())
    _sign_in(stack.client(), "nobody@finhive.local", stack.passwords[EMAIL])
    assert calls == [lp._DUMMY_HASH] * 2
    calls.clear()
    _sign_in(stack.client(), EMAIL, _wrong(stack))
    assert len(calls) == 2 and calls[0] != lp._DUMMY_HASH and calls[1] == lp._DUMMY_HASH


def test_five_failures_then_429_with_retry_after_for_a_known_and_an_unknown_account(stack):
    answers = {}
    for host, email in (("10.0.0.1", EMAIL), ("10.0.0.2", "nobody@finhive.local")):
        client = stack.client(host)
        for _ in range(MAX_FAILURES):
            assert _sign_in(client, email, _wrong(stack)).status_code == 401
        answers[email] = _sign_in(client, email, _wrong(stack))
    known, unknown = answers[EMAIL], answers["nobody@finhive.local"]
    assert known.status_code == unknown.status_code == 429
    assert known.json() == unknown.json()
    assert known.json()["code"] == "rate_limited"
    assert 1 <= int(known.headers["retry-after"]) <= WINDOW_SECONDS
    assert 1 <= int(unknown.headers["retry-after"]) <= WINDOW_SECONDS
    assert known.headers["content-type"].startswith("application/problem+json")
    assert EMAIL not in known.text


def test_a_locked_account_refuses_the_right_password_too_and_from_any_client(stack):
    for _ in range(MAX_FAILURES):
        _sign_in(stack.client("10.0.0.1"), EMAIL, _wrong(stack))
    got = _sign_in(stack.client("10.0.0.2"), EMAIL, stack.passwords[EMAIL])
    assert got.status_code == 429


def test_a_client_that_keeps_failing_is_locked_whichever_accounts_it_tries(stack):
    client = stack.client("10.0.0.1")
    for number in range(MAX_FAILURES):
        _sign_in(client, f"user{number}@finhive.local", "wrong-password")
    assert _sign_in(client, OTHER_EMAIL, stack.passwords[OTHER_EMAIL]).status_code == 429
    # another address is not affected
    other = _sign_in(stack.client("10.0.0.2"), OTHER_EMAIL, stack.passwords[OTHER_EMAIL])
    assert other.status_code == 200


def test_hosted_mode_one_clients_failures_do_not_lock_another_out_of_the_account(
    stack, monkeypatch
):
    """Democloud S2: the demo emails are public, so a stranger must not lock `owner@` out."""
    monkeypatch.setenv(config.HOSTED_ENV, "1")  # read when the app builds its throttle
    a, b = stack.client("198.51.100.1"), stack.client("198.51.100.2")
    for _ in range(MAX_FAILURES):
        assert _sign_in(a, EMAIL, _wrong(stack)).status_code == 401
    assert _sign_in(a, EMAIL, stack.passwords[EMAIL]).status_code == 429  # client A: locked
    assert _sign_in(b, EMAIL, stack.passwords[EMAIL]).status_code == 200  # client B: signs in


def test_hosted_mode_past_the_ceiling_a_quick_second_attempt_gets_429_and_no_thread_sleeps(
    stack, monkeypatch
):
    """C2 review S6: past the ceiling an attempt used to `time.sleep` in the route, holding one of
    AnyIO's worker threads (and parallel requests all slept at once, so it capped nothing). Now one
    attempt per second per account goes through and the rest get 429 `Retry-After: 1`."""
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)  # nothing may sleep; nothing is waited for
    now = [1000.0]
    stack.app.state.sign_in_throttle = SignInThrottle(
        per_client_accounts=True, ceiling=3, now=lambda: now[0]
    )
    for number in range(3):
        refused = _sign_in(stack.client(f"198.51.100.{number}"), EMAIL, _wrong(stack))
        assert refused.status_code == 401
    first = _sign_in(stack.client("198.51.100.50"), EMAIL, _wrong(stack))
    assert first.status_code == 401  # the first past the ceiling goes through
    quick = _sign_in(stack.client("198.51.100.51"), EMAIL, stack.passwords[EMAIL])
    assert quick.status_code == 429 and quick.headers["Retry-After"] == "1"
    now[0] += CEILING_DELAY_SECONDS + 0.5
    owner = _sign_in(stack.client("203.0.113.9"), EMAIL, stack.passwords[EMAIL])
    assert owner.status_code == 200  # never locked out: one attempt a second still gets in
    assert slept == []


def test_hosted_mode_addresses_in_one_ipv6_64_share_the_lock_out(stack, monkeypatch):
    """C2 review S6: a /64 is one host's whole range, so rotating addresses inside it must not
    reset the count (the rate limiter already keys by /64; the throttle now does too)."""
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    first = stack.client("2001:db8:1:2::1")
    for _ in range(MAX_FAILURES):
        assert _sign_in(first, EMAIL, _wrong(stack)).status_code == 401
    same_64 = _sign_in(stack.client("2001:db8:1:2:aaaa::9"), EMAIL, stack.passwords[EMAIL])
    assert same_64.status_code == 429  # the same /64: still locked out
    other_64 = _sign_in(stack.client("2001:db8:1:3::1"), EMAIL, stack.passwords[EMAIL])
    assert other_64.status_code == 200  # another /64 is another client


def test_outside_hosted_mode_the_account_still_locks_from_any_client(stack, monkeypatch):
    monkeypatch.delenv(config.HOSTED_ENV, raising=False)
    for number in range(MAX_FAILURES):
        _sign_in(stack.client(f"10.0.1.{number}"), EMAIL, _wrong(stack))
    got = _sign_in(stack.client("10.0.1.99"), EMAIL, stack.passwords[EMAIL])
    assert got.status_code == 429


def test_the_lock_ends_when_the_window_has_passed(stack):
    now = [1000.0]
    stack.app.state.sign_in_throttle = SignInThrottle(now=lambda: now[0])
    client = stack.client()
    for _ in range(MAX_FAILURES):
        _sign_in(client, EMAIL, _wrong(stack))
    assert _sign_in(client, EMAIL, stack.passwords[EMAIL]).status_code == 429
    now[0] += WINDOW_SECONDS + 1
    assert _sign_in(client, EMAIL, stack.passwords[EMAIL]).status_code == 200


def test_a_malformed_body_is_422_and_never_echoed(stack):
    client = stack.client()
    secret = "needle-" + secrets.token_hex(4)
    for body in (
        {},
        {"email": EMAIL},
        {"password": secret},
        {"email": EMAIL, "password": secret, "role": "owner"},
        {"email": "", "password": secret},
        {"email": EMAIL, "password": "p" * 1025 + secret},
        {"email": 5, "password": secret},
    ):
        got = client.post(TOKEN, json=body)
        assert got.status_code == 422, body
        assert got.json()["code"] == "validation_failed"
        assert secret not in got.text and EMAIL not in got.text


@pytest.mark.parametrize("path", [TOKEN, REFRESH, SIGN_OUT])
def test_a_body_over_4_kib_is_413(stack, path):
    got = stack.client().post(path, content=b'{"email":"' + b"a" * 5000 + b'"}')
    assert got.status_code == 413
    assert got.json()["code"] == "payload_too_large"


def test_no_log_line_or_metric_holds_an_email_a_password_or_a_token(stack, caplog):
    caplog.set_level(logging.DEBUG)
    client = stack.client()
    password = stack.passwords[EMAIL]
    good = _sign_in(client, EMAIL, password).json()
    _sign_in(client, EMAIL, _wrong(stack))
    _sign_in(client, "nobody@finhive.local", "nobody-password")
    client.post(REFRESH, json={"refresh_token": good["refresh_token"]})
    client.post(REFRESH, json={"refresh_token": "bogus-refresh-token"})
    client.post(SIGN_OUT, json={"refresh_token": good["refresh_token"]})
    for _ in range(MAX_FAILURES):
        _sign_in(client, "nobody@finhive.local", "nobody-password")  # reaches the 429 too
    seen = "\n".join([r.getMessage() for r in caplog.records] + stack.sink.keys)
    for secret in (
        EMAIL,
        "nobody@finhive.local",
        password,
        _wrong(stack),
        "nobody-password",
        good["access_token"],
        good["refresh_token"],
        "bogus-refresh-token",
    ):
        assert secret not in seen, secret[:6]
    assert set(stack.sink.keys) == {
        "POST /api/auth/token",
        "POST /api/auth/refresh",
        "POST /api/auth/sign-out",
    }


# --- POST /api/auth/refresh --------------------------------------------------------------


def test_refresh_returns_a_new_working_pair(stack):
    client = stack.client()
    first = _sign_in(client, EMAIL, stack.passwords[EMAIL]).json()
    got = client.post(REFRESH, json={"refresh_token": first["refresh_token"]})
    assert got.status_code == 200
    second = got.json()
    assert set(second) == {"access_token", "refresh_token", "expires_in", "token_type"}
    assert second["refresh_token"] != first["refresh_token"]
    me = client.get("/api/me", headers={"Authorization": f"Bearer {second['access_token']}"})
    assert me.status_code == 200


def test_an_unknown_refresh_token_is_401_and_not_echoed(stack):
    got = stack.client().post(REFRESH, json={"refresh_token": "made-up-" + secrets.token_hex(8)})
    assert got.status_code == 401 and got.json()["code"] == "invalid_token"
    assert "made-up" not in got.text


def test_a_used_refresh_token_is_401_and_ends_every_session_of_that_user(stack):
    client = stack.client()
    first = _sign_in(client, EMAIL, stack.passwords[EMAIL]).json()
    second = client.post(REFRESH, json={"refresh_token": first["refresh_token"]}).json()
    stack.clock.offset += lp.REUSE_GRACE_S + 5  # past the grace for two requests that raced
    reused = client.post(REFRESH, json={"refresh_token": first["refresh_token"]})
    assert reused.status_code == 401 and reused.json()["code"] == "invalid_token"
    # the stolen copy ended the newer session too
    after = client.post(REFRESH, json={"refresh_token": second["refresh_token"]})
    assert after.status_code == 401


def test_a_refresh_after_sign_out_is_401(stack):
    client = stack.client()
    tokens = _sign_in(client, EMAIL, stack.passwords[EMAIL]).json()
    out = client.post(SIGN_OUT, json={"refresh_token": tokens["refresh_token"]})
    assert out.status_code == 204 and out.content == b""
    got = client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]})
    assert got.status_code == 401 and got.json()["code"] == "invalid_token"


def test_an_expired_refresh_token_is_401(stack):
    client = stack.client()
    tokens = _sign_in(client, EMAIL, stack.passwords[EMAIL]).json()
    stack.clock.offset += lp.REFRESH_TTL_S + 1
    assert client.post(REFRESH, json={"refresh_token": tokens["refresh_token"]}).status_code == 401


# --- POST /api/auth/sign-out -------------------------------------------------------------


def test_sign_out_is_204_for_a_live_a_used_and_an_unknown_token_alike(stack):
    client = stack.client()
    tokens = _sign_in(client, EMAIL, stack.passwords[EMAIL]).json()
    for refresh_token in (tokens["refresh_token"], tokens["refresh_token"], "never-issued"):
        got = client.post(SIGN_OUT, json={"refresh_token": refresh_token})
        assert got.status_code == 204 and got.content == b""


# --- no bearer token needed; every other route unchanged ---------------------------------


def test_the_auth_routes_need_no_bearer_token_and_other_routes_still_do(stack):
    client = stack.client()
    assert _sign_in(client, EMAIL, stack.passwords[EMAIL]).status_code == 200
    for method, path in (
        ("GET", "/api/me"),
        ("GET", "/api/securities"),
        ("PUT", "/api/me/preferences"),
    ):
        assert client.request(method, path).status_code == 401, path
