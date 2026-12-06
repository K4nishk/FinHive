"""One WARNING line for each sign-in event worth an alarm (wave 4b, lane W-SEC; OWASP A09).

A refused sign-in, a lockout and a refresh-token reuse that ends a session each write one line with
a fixed event name and nothing else. The lines carry no email, password, token, cookie value, user
id or address: each test feeds REAL values through the real container and then searches everything
the logging system captured for them.
"""

from __future__ import annotations

import logging
import secrets
import time
from http.cookies import SimpleCookie
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.container import Container
from loan_manager.infrastructure.auth import local_provider as lp
from loan_manager.infrastructure.auth.throttle import MAX_FAILURES
from loan_manager.infrastructure.database.session import DatabaseSession

EMAIL = "owner@finhive.local"
UNKNOWN_EMAIL = "nobody@finhive.local"
WRONG_PASSWORD = "not-the-password-7731"  # noqa: S105 - a made-up wrong password
UNKNOWN_PASSWORD = "nobody-password-9902"  # noqa: S105 - a made-up password
PEER = "10.0.0.1"
TOKEN = "/api/auth/token"  # noqa: S105 - a URL path
REFRESH = "/api/auth/refresh"
COOKIE = {"X-FinHive-Session": "cookie"}

REFUSED = "sign_in_refused"
LOCKED_OUT = "sign_in_locked_out"
REUSED = "refresh_token_reuse"
EVENTS = (REFUSED, LOCKED_OUT, REUSED)


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    provider = container.identity_provider()
    clock = SimpleNamespace(offset=0)
    provider._now = lambda: time.time() + clock.offset
    password = secrets.token_urlsafe(16)
    user_id = provider.add_account(EMAIL, password)
    container.memberships().add(Membership(user_id, "org-1", "Test Org", Role.OWNER, True))
    app = create_app(container, extra_routers=service_routers())

    def client() -> TestClient:
        return TestClient(app, raise_server_exceptions=False, client=(PEER, 50000))

    yield SimpleNamespace(
        app=app,
        container=container,
        clock=clock,
        password=password,
        user_id=user_id,
        client=client,
    )
    container.shutdown()


def _sign_in(client: TestClient, email: str, password: str, headers: dict | None = None):
    return client.post(TOKEN, json={"email": email, "password": password}, headers=headers)


def _event_lines(caplog) -> list[logging.LogRecord]:
    """Every record that is one of the three events, or starts as one (so a line that grew an
    extra word or value is found, and the tests then fail on it)."""
    return [r for r in caplog.records if r.getMessage().startswith(EVENTS)]


def _everything_logged(caplog) -> str:
    """Every message, every argument and every extra attribute of every captured record."""
    parts = [caplog.text]
    for record in caplog.records:
        parts.append(record.getMessage())
        parts.append(repr(record.args))
        parts.append(repr(record.__dict__))
    return "\n".join(parts)


def _assert_holds_none_of(caplog, secrets_: dict[str, str]) -> None:
    seen = _everything_logged(caplog)
    for label, value in secrets_.items():
        assert value, label
        assert value not in seen, f"the log holds the {label}"


# --- one line per event --------------------------------------------------------------------


def test_a_wrong_password_writes_one_sign_in_refused_warning(stack, caplog):
    caplog.set_level(logging.DEBUG)
    got = _sign_in(stack.client(), EMAIL, WRONG_PASSWORD)
    assert got.status_code == 401
    lines = _event_lines(caplog)
    assert [r.getMessage() for r in lines] == [REFUSED]
    assert lines[0].levelno == logging.WARNING


def test_an_unknown_email_writes_the_very_same_line(stack, caplog):
    caplog.set_level(logging.DEBUG)
    got = _sign_in(stack.client(), UNKNOWN_EMAIL, UNKNOWN_PASSWORD)
    assert got.status_code == 401
    lines = _event_lines(caplog)
    assert [(r.getMessage(), r.levelno, r.args) for r in lines] == [
        (REFUSED, logging.WARNING, ())
    ]


def test_a_good_sign_in_writes_no_event_line(stack, caplog):
    caplog.set_level(logging.DEBUG)
    assert _sign_in(stack.client(), EMAIL, stack.password).status_code == 200
    assert _event_lines(caplog) == []


def test_the_lockout_writes_one_sign_in_locked_out_warning_per_refused_attempt(stack, caplog):
    client = stack.client()
    for _ in range(MAX_FAILURES):
        assert _sign_in(client, EMAIL, WRONG_PASSWORD).status_code == 401
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    got = _sign_in(client, EMAIL, stack.password)  # even the right password is locked out
    assert got.status_code == 429
    lines = _event_lines(caplog)
    assert [r.getMessage() for r in lines] == [LOCKED_OUT]
    assert lines[0].levelno == logging.WARNING
    assert _sign_in(client, EMAIL, stack.password).status_code == 429
    assert [r.getMessage() for r in _event_lines(caplog)] == [LOCKED_OUT, LOCKED_OUT]


def test_a_refresh_token_reuse_that_ends_the_sessions_writes_one_warning(stack, caplog):
    client = stack.client()
    first = _sign_in(client, EMAIL, stack.password).json()
    client.post(REFRESH, json={"refresh_token": first["refresh_token"]})  # rotates it
    stack.clock.offset += lp.REUSE_GRACE_S + 5  # past the grace for two requests that raced
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    reused = client.post(REFRESH, json={"refresh_token": first["refresh_token"]})
    assert reused.status_code == 401
    lines = _event_lines(caplog)
    assert [r.getMessage() for r in lines] == [REUSED]
    assert lines[0].levelno == logging.WARNING


def test_a_refresh_inside_the_grace_window_or_with_an_unknown_token_writes_no_reuse_line(
    stack, caplog
):
    client = stack.client()
    first = _sign_in(client, EMAIL, stack.password).json()
    caplog.set_level(logging.DEBUG)
    client.post(REFRESH, json={"refresh_token": first["refresh_token"]})
    again = client.post(REFRESH, json={"refresh_token": first["refresh_token"]})  # two raced
    assert again.status_code == 200
    assert client.post(REFRESH, json={"refresh_token": "bogus-refresh"}).status_code == 401
    assert _event_lines(caplog) == []


# --- what the lines never hold ---------------------------------------------------------------


def test_the_event_lines_hold_no_email_password_token_cookie_user_id_or_address(stack, caplog):
    caplog.set_level(logging.DEBUG)
    client = stack.client()
    good = _sign_in(client, EMAIL, stack.password).json()
    _sign_in(client, EMAIL, WRONG_PASSWORD)  # refused
    _sign_in(client, UNKNOWN_EMAIL, UNKNOWN_PASSWORD)  # refused, unknown account
    for _ in range(MAX_FAILURES):
        _sign_in(client, UNKNOWN_EMAIL, UNKNOWN_PASSWORD)  # until it locks
    locked = _sign_in(client, EMAIL, stack.password)  # locked out
    assert locked.status_code == 429
    # a reuse in body mode ...
    client.post(REFRESH, json={"refresh_token": good["refresh_token"]})
    stack.clock.offset += lp.REUSE_GRACE_S + 5
    client.post(REFRESH, json={"refresh_token": good["refresh_token"]})
    # ... and in cookie mode (another client address, so the lockout does not hide it)
    other = TestClient(stack.app, raise_server_exceptions=False, client=("10.9.9.9", 50001))
    cookie_signed = _sign_in(other, EMAIL, stack.password, COOKIE)
    assert cookie_signed.status_code == 200
    jar = SimpleCookie()
    jar.load(cookie_signed.headers["set-cookie"])
    cookie_first = jar["finhive_refresh"].value
    assert cookie_first
    other.post(REFRESH, headers=COOKIE)
    stack.clock.offset += lp.REUSE_GRACE_S + 5
    cookie_reuse = stack.client().post(
        REFRESH, headers={**COOKIE, "Cookie": f"finhive_refresh={cookie_first}"}
    )
    assert cookie_reuse.status_code == 401
    _assert_holds_none_of(
        caplog,
        {
            "email": EMAIL,
            "unknown email": UNKNOWN_EMAIL,
            "local part of the email": EMAIL.split("@", 1)[0],
            "password": stack.password,
            "wrong password": WRONG_PASSWORD,
            "unknown account's password": UNKNOWN_PASSWORD,
            "access token": good["access_token"],
            "refresh token": good["refresh_token"],
            "cookie value": cookie_first,
            "user id": stack.user_id,
            "address": PEER,
            "other address": "10.9.9.9",
        },
    )
    # and the three events did all happen, each as exactly its fixed name
    assert {r.getMessage() for r in _event_lines(caplog)} == set(EVENTS)


def test_each_event_line_is_the_fixed_name_and_nothing_else(stack, caplog):
    caplog.set_level(logging.DEBUG)
    client = stack.client()
    assert _sign_in(client, EMAIL, stack.password).status_code == 200
    _sign_in(client, EMAIL, WRONG_PASSWORD)
    for _ in range(MAX_FAILURES):
        _sign_in(client, EMAIL, WRONG_PASSWORD)
    lines = _event_lines(caplog)
    assert lines  # the refusals and the lockout are there
    for record in lines:
        assert record.args in (None, ())
        assert record.exc_info is None
        assert record.getMessage() in EVENTS
