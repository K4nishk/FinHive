"""Lane H-FIX1, slice 5 (H1 threat model T6): the purge endpoint for Cloud Scheduler.

`POST /api/internal/purge` exists only in hosted mode and takes only a Google OIDC token for this
service's URL from the scheduler's service account. The first group of tests fakes the verifier;
the second signs real tokens with a test key, so audience, expiry and issuer are really checked.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import lifecycle
from loan_manager.api.app import create_app
from loan_manager.api.purge_endpoint import GoogleOidcVerifier

AUDIENCE = "https://finhive-api-abc123-uc.a.run.app"
CALLER = "scheduler@finhive-prod.iam.gserviceaccount.com"
PATH = "/api/internal/purge"


@pytest.fixture
def hosted(monkeypatch):
    def set_up(*, on: bool = True, audience: str | None = AUDIENCE, caller: str | None = CALLER):
        for name in (config.HOSTED_ENV, config.PURGE_AUDIENCE_ENV, config.PURGE_CALLER_ENV):
            monkeypatch.delenv(name, raising=False)
        if on:
            monkeypatch.setenv(config.HOSTED_ENV, "1")
            # the Host guard (B1) answers only listed hosts; TestClient's own Host is `testserver`
            monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
        if audience:
            monkeypatch.setenv(config.PURGE_AUDIENCE_ENV, audience)
        if caller:
            monkeypatch.setenv(config.PURGE_CALLER_ENV, caller)

    return set_up


@pytest.fixture
def purges(monkeypatch):
    calls: list[object] = []

    def fake(container):
        calls.append(container)
        return 3

    monkeypatch.setattr(lifecycle, "purge_expired_or_raise", fake)
    return calls


def _client(verifier=None) -> TestClient:
    app = create_app(SimpleNamespace())
    if verifier is not None:
        app.state.oidc_verifier = verifier
    return TestClient(app)


def _bearer(token: str = "t") -> dict[str, str]:  # noqa: S107 - a fake token in a test
    return {"Authorization": f"Bearer {token}"}


def _claims(**over):
    return {"email": CALLER, "email_verified": True, **over}


# ---- the route, with a faked verifier ---------------------------------------------------------


def test_the_right_token_runs_the_purge(hosted, purges):
    hosted()
    seen: list[tuple[str, str]] = []

    def verifier(token, audience):
        seen.append((token, audience))
        return _claims()

    got = _client(verifier).post(PATH, headers=_bearer("abc"))
    # lane KEYDUE (Q199): the same call also runs the key reminder check; this container has none
    assert got.status_code == 200 and got.json()["purged"] == 3
    assert seen == [("abc", AUDIENCE)]  # the audience asked for is the configured service URL
    assert len(purges) == 1


def test_no_token_is_401_and_nothing_is_purged(hosted, purges):
    hosted()
    client = _client(lambda t, a: _claims())
    for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Basic abc"}):
        got = client.post(PATH, headers=headers)
        assert got.status_code == 401, headers
        assert got.headers["www-authenticate"] == "Bearer"
    assert purges == []


@pytest.mark.parametrize("reason", ["wrong audience", "expired", "bad signature"])
def test_a_token_the_verifier_rejects_is_401(hosted, purges, reason):
    hosted()

    def verifier(token, audience):
        raise jwt.InvalidTokenError(reason)

    got = _client(verifier).post(PATH, headers=_bearer())
    assert got.status_code == 401 and purges == []
    assert reason not in got.text


def test_a_valid_token_for_another_email_is_403(hosted, purges):
    hosted()
    client = _client(lambda t, a: _claims(email="someone@example.com"))
    assert client.post(PATH, headers=_bearer()).status_code == 403
    assert purges == []


def test_an_unverified_email_is_403(hosted, purges):
    hosted()
    for claims in (_claims(email_verified=False), {"email": CALLER}):
        assert _client(lambda t, a, c=claims: c).post(PATH, headers=_bearer()).status_code == 403
    assert purges == []


def test_with_no_audience_or_caller_configured_every_call_is_403(hosted, purges):
    for missing in ({"audience": None}, {"caller": None}):
        hosted(**missing)
        got = _client(lambda t, a: _claims()).post(PATH, headers=_bearer())
        assert got.status_code == 403
    assert purges == []


def test_a_purge_that_fails_answers_5xx_with_a_fixed_body(hosted, monkeypatch):
    hosted()

    def boom(uow, clock):
        raise RuntimeError("ledger said: borrower Asha 5000")

    monkeypatch.setattr(
        "loan_manager.application.use_cases.reports.purge_expired_reports.purge_expired_reports",
        boom,
    )
    app = create_app(SimpleNamespace(get_uow=None, clock=None))
    app.state.oidc_verifier = lambda t, a: _claims()
    got = TestClient(app).post(PATH, headers=_bearer())
    assert got.status_code in (500, 503)
    assert "Asha" not in got.text and "RuntimeError" not in got.text and "ledger" not in got.text


def test_the_in_process_purge_still_swallows_a_failure(monkeypatch):
    def boom(uow, clock):
        raise RuntimeError("x")

    monkeypatch.setattr(
        "loan_manager.application.use_cases.reports.purge_expired_reports.purge_expired_reports",
        boom,
    )
    assert lifecycle.purge_expired(SimpleNamespace(get_uow=None, clock=None)) == 0


def test_the_route_is_absent_outside_hosted_mode(hosted, purges):
    hosted(on=False)
    app = create_app(SimpleNamespace())
    assert PATH not in {getattr(r, "path", None) for r in app.routes}
    assert not hasattr(app.state, "oidc_verifier")
    assert TestClient(app).post(PATH, headers=_bearer()).status_code in (404, 405)
    assert purges == []


# ---- the real verifier, with a test key -------------------------------------------------------

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _token(**over) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": AUDIENCE,
        "exp": now + 300,
        "iat": now,
        "email": CALLER,
        "email_verified": True,
        **over,
    }
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, KEY, algorithm="RS256")


def _real() -> GoogleOidcVerifier:
    return GoogleOidcVerifier(key_for=lambda token: KEY.public_key())


def test_a_real_token_for_this_service_is_accepted_end_to_end(hosted, purges):
    hosted()
    got = _client(_real()).post(PATH, headers=_bearer(_token()))
    assert got.status_code == 200 and len(purges) == 1


@pytest.mark.parametrize(
    ("what", "token"),
    [
        ("wrong audience", lambda: _token(aud="https://other.example")),
        ("expired", lambda: _token(exp=int(time.time()) - 10)),
        ("not Google", lambda: _token(iss="https://evil.example")),
        ("no expiry", lambda: _token(exp=None)),
        ("no email", lambda: _token(email=None)),
        ("another key", lambda: jwt.encode(
            {"iss": "https://accounts.google.com", "aud": AUDIENCE, "exp": int(time.time()) + 99,
             "email": CALLER, "email_verified": True},
            rsa.generate_private_key(public_exponent=65537, key_size=2048),
            algorithm="RS256",
        )),
        ("unsigned", lambda: jwt.encode(
            {"iss": "https://accounts.google.com", "aud": AUDIENCE, "exp": int(time.time()) + 99,
             "email": CALLER}, None, algorithm="none",
        )),
    ],
)
def test_a_real_token_that_is_wrong_in_any_way_is_401(hosted, purges, what, token):
    hosted()
    got = _client(_real()).post(PATH, headers=_bearer(token()))
    assert got.status_code == 401, what
    assert purges == []


def test_a_real_token_for_another_account_is_403(hosted, purges):
    hosted()
    got = _client(_real()).post(PATH, headers=_bearer(_token(email="x@example.com")))
    assert got.status_code == 403 and purges == []


def test_the_default_verifier_asks_googles_published_keys(monkeypatch):
    asked: list[str] = []

    class Fake:
        def __init__(self, url, timeout):
            asked.append(f"{url} timeout={timeout}")

        def get_signing_key_from_jwt(self, token):
            return SimpleNamespace(key=KEY.public_key())

    monkeypatch.setattr(jwt, "PyJWKClient", Fake)
    assert GoogleOidcVerifier()(_token(), AUDIENCE)["email"] == CALLER
    assert asked == ["https://www.googleapis.com/oauth2/v3/certs timeout=5"]


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, (None, None)),
        ({"FINHIVE_PURGE_AUDIENCE": " u ", "FINHIVE_PURGE_CALLER": "c"}, ("u", "c")),
        ({"FINHIVE_PURGE_AUDIENCE": ""}, (None, None)),
    ],
)
def test_the_purge_settings(env, expected):
    assert config.purge_settings(env) == expected
