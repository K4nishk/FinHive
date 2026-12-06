"""Cookie mode of the three sign-in routes (wave 4b, lane 4b-1; Q96, OWASP API2).

The web page asks for it with `X-FinHive-Session: cookie`. Through the real Container, the real
local provider and a throwaway ledger, driven by TestClient. Body mode keeps its own tests
(`test_api_auth.py`); here every test either uses the header or proves that without it nothing
changes.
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
from loan_manager.infrastructure.database.session import DatabaseSession

EMAIL = "owner@finhive.local"
TOKEN = "/api/auth/token"  # noqa: S105 - a URL path
REFRESH = "/api/auth/refresh"
SIGN_OUT = "/api/auth/sign-out"
COOKIE = {"X-FinHive-Session": "cookie"}
NAME = "finhive_refresh"
OWN_ORIGIN = "http://testserver"
EVIL = {"Origin": "https://evil.example"}


class _Sink:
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
    password = secrets.token_urlsafe(16)
    user_id = provider.add_account(EMAIL, password)
    container.memberships().add(Membership(user_id, "org-1", "Test Org", Role.OWNER, True))
    sink = _Sink()
    app = create_app(container, extra_routers=service_routers(), metrics=sink)

    def client(base_url: str = "http://testserver") -> TestClient:
        return TestClient(
            app, raise_server_exceptions=False, client=("10.0.0.1", 50000), base_url=base_url
        )

    yield SimpleNamespace(
        container=container, clock=clock, password=password, client=client, sink=sink
    )
    container.shutdown()


def _sign_in(client: TestClient, password: str, headers: dict | None = None):
    return client.post(
        TOKEN, json={"email": EMAIL, "password": password}, headers={**COOKIE, **(headers or {})}
    )


def _set_cookie(response) -> SimpleCookie:
    jar: SimpleCookie = SimpleCookie()
    for line in response.headers.get_list("set-cookie"):
        jar.load(line)
    return jar


def _value(response) -> str:
    return _set_cookie(response)[NAME].value


def _is_cleared(response) -> bool:
    jar = _set_cookie(response)
    if NAME not in jar:
        return False
    morsel = jar[NAME]
    return morsel.value == "" and morsel["max-age"] == "0" and morsel["path"] == "/api/auth"


def _with_cookie(value: str, **headers) -> dict:
    return {**COOKIE, "Cookie": f"{NAME}={value}", **headers}


# --- sign-in -------------------------------------------------------------------------------


def test_cookie_sign_in_puts_the_refresh_token_in_a_cookie_and_not_in_the_body(stack):
    got = _sign_in(stack.client(), stack.password)
    assert got.status_code == 200
    body = got.json()
    assert set(body) == {"access_token", "expires_in", "token_type"}
    assert "refresh_token" not in got.text
    assert _value(got) and _value(got) not in got.text


def test_the_cookie_is_http_only_same_site_strict_scoped_to_auth_and_lives_as_long_as_the_token(
    stack,
):
    morsel = _set_cookie(_sign_in(stack.client(), stack.password))[NAME]
    assert morsel["httponly"] is True
    assert morsel["samesite"].lower() == "strict"
    assert morsel["path"] == "/api/auth"
    assert int(morsel["max-age"]) == lp.REFRESH_TTL_S
    assert not morsel["secure"]  # plain http://127.0.0.1 cannot carry a Secure cookie
    assert not morsel["domain"]  # host-only


def test_the_cookie_is_secure_when_the_request_came_over_https(stack):
    got = _sign_in(stack.client("https://testserver"), stack.password)
    assert _set_cookie(got)[NAME]["secure"] is True


def test_without_the_header_sign_in_is_body_mode_and_sets_no_cookie(stack):
    got = stack.client().post(TOKEN, json={"email": EMAIL, "password": stack.password})
    assert got.status_code == 200
    assert set(got.json()) == {"access_token", "refresh_token", "expires_in", "token_type"}
    assert "set-cookie" not in got.headers


def test_a_header_value_other_than_cookie_is_body_mode(stack):
    got = stack.client().post(
        TOKEN,
        json={"email": EMAIL, "password": stack.password},
        headers={"X-FinHive-Session": "bearer"},
    )
    assert "refresh_token" in got.json() and "set-cookie" not in got.headers


def test_a_failed_cookie_sign_in_sets_no_cookie(stack):
    got = _sign_in(stack.client(), stack.password + "x")
    assert got.status_code == 401 and got.json()["code"] == "invalid_credentials"
    assert "set-cookie" not in got.headers


# --- refresh -------------------------------------------------------------------------------


def test_refresh_reads_the_cookie_rotates_it_and_answers_without_a_refresh_token(stack):
    client = stack.client()
    first = _sign_in(client, stack.password)
    got = client.post(REFRESH, headers=COOKIE)  # no body, the jar sends the cookie
    assert got.status_code == 200
    assert set(got.json()) == {"access_token", "expires_in", "token_type"}
    assert _value(got) != _value(first)
    me = client.get("/api/me", headers={"Authorization": f"Bearer {got.json()['access_token']}"})
    assert me.status_code == 200 and me.json()["role"] == "owner"


def test_a_missing_cookie_is_401_and_the_answer_clears_the_cookie(stack):
    got = stack.client().post(REFRESH, headers=COOKIE)
    assert got.status_code == 401 and got.json()["code"] == "invalid_token"
    assert _is_cleared(got)


def test_a_tampered_cookie_is_401_and_not_echoed(stack):
    real = _value(_sign_in(stack.client(), stack.password))
    for bad in (real[:-1] + ("A" if real[-1] != "A" else "B"), "made-up-" + secrets.token_hex(8)):
        got = stack.client().post(REFRESH, headers=_with_cookie(bad))
        assert got.status_code == 401 and got.json()["code"] == "invalid_token"
        assert bad not in got.text and _is_cleared(got)


def test_an_oversized_cookie_is_401(stack):
    got = stack.client().post(REFRESH, headers=_with_cookie("a" * 600))
    assert got.status_code == 401 and _is_cleared(got)


def test_a_reused_cookie_is_401_and_ends_every_session_of_that_user(stack):
    client = stack.client()
    first = _value(_sign_in(client, stack.password))
    second = _value(client.post(REFRESH, headers=COOKIE))
    stack.clock.offset += lp.REUSE_GRACE_S + 5
    reused = stack.client().post(REFRESH, headers=_with_cookie(first))
    assert reused.status_code == 401 and _is_cleared(reused)
    after = stack.client().post(REFRESH, headers=_with_cookie(second))
    assert after.status_code == 401  # the stolen copy ended the newer session too


def test_an_expired_cookie_is_401(stack):
    value = _value(_sign_in(stack.client(), stack.password))
    stack.clock.offset += lp.REFRESH_TTL_S + 1
    got = stack.client().post(REFRESH, headers=_with_cookie(value))
    assert got.status_code == 401 and _is_cleared(got)


def test_the_cookie_is_not_read_without_the_header(stack):
    value = _value(_sign_in(stack.client(), stack.password))
    # a cross-site form cannot add the header: with the cookie but without it, nothing is done
    no_body = stack.client().post(REFRESH, headers={"Cookie": f"{NAME}={value}"})
    assert no_body.status_code == 422 and no_body.json()["errors"] == [
        {"loc": ["body"], "code": "missing"}
    ]
    assert "set-cookie" not in no_body.headers
    # and it is still good: the failed attempt did not use it up
    assert stack.client().post(REFRESH, headers=_with_cookie(value)).status_code == 200


def test_the_cookie_is_not_read_by_body_mode_sign_out_either(stack):
    value = _value(_sign_in(stack.client(), stack.password))
    got = stack.client().post(SIGN_OUT, headers={"Cookie": f"{NAME}={value}"})
    assert got.status_code == 422
    assert stack.client().post(REFRESH, headers=_with_cookie(value)).status_code == 200


def test_body_mode_still_needs_its_body_and_answers_the_usual_422(stack):
    for path in (REFRESH, SIGN_OUT):
        got = stack.client().post(path)
        assert got.status_code == 422 and got.json()["code"] == "validation_failed"
        assert got.json()["errors"] == [{"loc": ["body"], "code": "missing"}]


# --- sign-out ------------------------------------------------------------------------------


def test_sign_out_revokes_the_cookies_token_and_clears_the_cookie(stack):
    client = stack.client()
    value = _value(_sign_in(client, stack.password))
    out = client.post(SIGN_OUT, headers=COOKIE)
    assert out.status_code == 204 and out.content == b"" and _is_cleared(out)
    after = stack.client().post(REFRESH, headers=_with_cookie(value))
    assert after.status_code == 401


def test_sign_out_is_204_with_no_cookie_a_bogus_cookie_or_a_used_one(stack):
    for headers in (COOKIE, _with_cookie("never-issued"), _with_cookie("a" * 600)):
        got = stack.client().post(SIGN_OUT, headers=headers)
        assert got.status_code == 204 and _is_cleared(got)


# --- cross-site ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "http://testserver.evil.example",
        "null",
        "https://testserver",  # the right host with the wrong scheme
        "http://testserver:9999",  # the right host with another port
    ],
)
def test_a_cookie_mode_request_from_another_origin_is_403_on_every_route(stack, origin):
    client = stack.client()
    value = _value(_sign_in(client, stack.password))
    headers = _with_cookie(value, Origin=origin)
    for path, kwargs in (
        (TOKEN, {"json": {"email": EMAIL, "password": stack.password}}),
        (REFRESH, {}),
        (SIGN_OUT, {}),
    ):
        got = stack.client().post(path, headers=headers, **kwargs)
        assert got.status_code == 403, path
        assert got.json()["code"] == "cross_site_refused"
        assert "set-cookie" not in got.headers and value not in got.text
    # nothing was used up or revoked: the cookie still refreshes
    assert stack.client().post(REFRESH, headers=_with_cookie(value)).status_code == 200


def test_a_cross_site_sign_in_with_the_right_password_issues_nothing(stack):
    got = _sign_in(stack.client(), stack.password, headers=EVIL)
    assert got.status_code == 403
    assert "set-cookie" not in got.headers and "access_token" not in got.text


def test_the_pages_own_origin_is_allowed(stack):
    client = stack.client()
    assert _sign_in(client, stack.password, headers={"Origin": OWN_ORIGIN}).status_code == 200
    got = client.post(REFRESH, headers={**COOKIE, "Origin": OWN_ORIGIN})
    assert got.status_code == 200


def test_the_origin_is_ignored_in_body_mode(stack):
    got = stack.client().post(
        TOKEN, json={"email": EMAIL, "password": stack.password}, headers=EVIL
    )
    assert got.status_code == 200 and "refresh_token" in got.json()


# --- logs ----------------------------------------------------------------------------------


def test_no_log_line_or_metric_holds_a_cookie_or_token_value(stack, caplog):
    caplog.set_level(logging.DEBUG)
    client = stack.client()
    signed = _sign_in(client, stack.password)
    first = _value(signed)
    rotated = client.post(REFRESH, headers=COOKIE)
    second = _value(rotated)
    stack.client().post(REFRESH, headers=_with_cookie("bogus-cookie-value"))
    stack.client().post(REFRESH, headers=_with_cookie(second, Origin="https://evil.example"))
    client.post(SIGN_OUT, headers=COOKIE)
    seen = "\n".join([r.getMessage() for r in caplog.records] + stack.sink.keys)
    for secret in (
        first,
        second,
        "bogus-cookie-value",
        signed.json()["access_token"],
        rotated.json()["access_token"],
        stack.password,
        EMAIL,
    ):
        assert secret not in seen, secret[:6]
