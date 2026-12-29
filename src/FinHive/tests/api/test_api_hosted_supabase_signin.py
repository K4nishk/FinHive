"""Lane AUTHENV item 3 (H-Q5): a hosted sign-in end to end, with a fake Supabase.

The service starts in hosted mode with `FINHIVE_AUTH_PROVIDER=supabase` (no settings file), the
members are made by the `add_member` command, and people sign in through `POST /api/auth/token`.
The fake Supabase answers the password grant and the JWKS over `httpx.MockTransport`: nothing
leaves this process and no real project is called. Roles come from `memberships`: the token's own
`role` claims are ignored. Runs on SQLite and, with `FINHIVE_TEST_POSTGRES_URL`, on Postgres.
"""

from __future__ import annotations

import base64
import json
import time
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.container import Container
from finhive_app.infrastructure.auth import supabase_provider
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.tools import add_member

URL = "https://fake-project.supabase.test"
ISS = f"{URL}/auth/v1"
ANON = "anon-fake-key-value"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEOPLE = {  # email -> (user id, password, role the owner gives them or None)
    "owner@pilot.test": ("aaaaaaaa-0000-4000-8000-000000000001", "pw-owner-1234567", "owner"),
    "book@pilot.test": ("aaaaaaaa-0000-4000-8000-000000000002", "pw-book-12345678", "bookkeeper"),
    "view@pilot.test": ("aaaaaaaa-0000-4000-8000-000000000003", "pw-view-12345678", "viewer"),
    "nobody@pilot.test": ("aaaaaaaa-0000-4000-8000-000000000004", "pw-nobody-123456", None),
}


def _jwks() -> dict:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    jwk.update(kid="k1", alg="RS256", use="sig")
    return {"keys": [jwk]}


def _token(user_id: str, email: str, signer=KEY, **claims) -> str:
    body = {
        "sub": user_id,
        "email": email,
        "aud": "authenticated",
        "iss": ISS,
        "iat": int(time.time()),
        "exp": int(time.time()) + 600,
        "role": "authenticated",
    }
    body.update(claims)
    return jwt.encode(body, signer, algorithm="RS256", headers={"kid": "k1"})


def _fake_supabase(request: httpx.Request) -> httpx.Response:
    assert str(request.url).startswith(URL)  # nothing else is ever called
    if request.url.path.endswith("/.well-known/jwks.json"):
        return httpx.Response(200, json=_jwks())
    if request.url.path.endswith("/auth/v1/token"):
        assert request.headers["apikey"] == ANON
        if request.url.params["grant_type"] == "password":
            sent = json.loads(request.content)
            person = PEOPLE.get(sent["email"])
            if person is None or person[1] != sent["password"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            token = _token(person[0], sent["email"])
            return httpx.Response(
                200,
                json={
                    "access_token": token,
                    "refresh_token": "fake-refresh",
                    "expires_at": int(time.time()) + 600,
                },
            )
    return httpx.Response(404)


@pytest.fixture
def hosted_supabase(monkeypatch):
    for name in (config.GO_LIVE_ENV, config.PUBLIC_ORIGIN_ENV, config.DEMO_EPHEMERAL_ENV):
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        config.HOSTED_ENV: "1",
        config.ALLOWED_HOSTS_ENV: "testserver",
        config.PROXY_KEY_ENV: "k" * 20,
        config.GO_LIVE_ENV: "1",  # a fresh ledger: T12 is not what is tested here
        config.AUTH_PROVIDER_ENV: "supabase",
        config.SUPABASE_URL_ENV: URL,
        config.SUPABASE_ANON_KEY_ENV: ANON,
        "FINHIVE_KEY_VERSION": "1",
        "FINHIVE_MASTER_KEY_V1": base64.b64encode(b"\x42" * 32).decode(),
    }.items():
        monkeypatch.setenv(name, value)
    # The provider builds its own httpx client: give it one that talks to the fake only.
    fake_httpx = SimpleNamespace(
        Client=lambda **kw: httpx.Client(transport=httpx.MockTransport(_fake_supabase)),
        HTTPError=httpx.HTTPError,
    )
    monkeypatch.setattr(supabase_provider, "httpx", fake_httpx)

    # The owner's steps: upgrade the ledger, then make the members by command.
    DatabaseSession.initialize(config.DB_PATH)
    Container().upgrade_ledger()
    DatabaseSession.get_engine().dispose()
    for email, (user_id, _password, role) in PEOPLE.items():
        if role is not None:
            assert add_member.main(["--user-id", user_id, "--role", role, "--email", email]) == 0
    with TestClient(
        create_app(extra_routers=service_routers()), raise_server_exceptions=False
    ) as client:
        yield client


def _sign_in(client: TestClient, email: str, password: str | None = None):
    password = PEOPLE[email][1] if password is None else password
    return client.post("/api/auth/token", json={"email": email, "password": password})


def _auth(client: TestClient, email: str) -> dict[str, str]:
    answer = _sign_in(client, email)
    assert answer.status_code == 200
    return {"Authorization": f"Bearer {answer.json()['access_token']}"}


def test_the_service_runs_on_the_supabase_provider(hosted_supabase) -> None:
    assert hosted_supabase.app.state.container.identity_provider().name == "supabase"


@pytest.mark.parametrize("email", [e for e, p in PEOPLE.items() if p[2]])
def test_each_member_signs_in_and_gets_the_role_the_command_gave(hosted_supabase, email) -> None:
    me = hosted_supabase.get("/api/me", headers=_auth(hosted_supabase, email))
    assert me.status_code == 200
    assert me.json()["role"] == PEOPLE[email][2]
    assert me.json()["user_id"] == PEOPLE[email][0]


def test_a_wrong_password_is_one_401(hosted_supabase) -> None:
    answer = _sign_in(hosted_supabase, "owner@pilot.test", "wrong-password-xx")
    assert answer.status_code == 401 and answer.json()["code"] == "invalid_credentials"
    assert "owner@pilot.test" not in answer.text


def test_the_routes_are_gated_by_the_role_in_memberships(hosted_supabase) -> None:
    client = hosted_supabase
    owner, book, view = (
        _auth(client, e) for e in ("owner@pilot.test", "book@pilot.test", "view@pilot.test")
    )
    # viewer and up read securities
    for headers in (owner, book, view):
        assert client.get("/api/securities", headers=headers).status_code == 200
    # bookkeeper and up write a security: a viewer is refused before the (empty) body is looked at
    assert client.post("/api/securities", json={}, headers=view).status_code == 403
    for headers in (owner, book):
        assert client.post("/api/securities", json={}, headers=headers).status_code not in (
            401,
            403,
        )
    # the owner alone reads the key status
    assert client.get("/api/account/key", headers=owner).status_code not in (401, 403)
    for headers in (book, view):
        refused = client.get("/api/account/key", headers=headers)
        assert refused.status_code == 403 and refused.json()["code"] == "forbidden"


def test_a_user_with_no_membership_gets_403_no_membership(hosted_supabase) -> None:
    client = hosted_supabase
    headers = _auth(client, "nobody@pilot.test")  # Supabase knows them: the sign-in works
    for path in ("/api/me", "/api/securities", "/api/account/key"):
        answer = client.get(path, headers=headers)
        assert answer.status_code == 403 and answer.json()["code"] == "no_membership", path
        assert (
            "nobody@pilot.test" not in answer.text
            and PEOPLE["nobody@pilot.test"][0] not in answer.text
        )


def test_a_removed_member_is_refused_on_the_next_call(hosted_supabase) -> None:
    client = hosted_supabase
    headers = _auth(client, "view@pilot.test")
    assert client.get("/api/securities", headers=headers).status_code == 200
    assert add_member.main(["--remove", "--user-id", PEOPLE["view@pilot.test"][0]]) == 0
    answer = client.get("/api/securities", headers=headers)  # the same, still valid token
    assert answer.status_code == 403 and answer.json()["code"] == "no_membership"


@pytest.mark.parametrize("claim", ["owner", "service_role", "admin"])
def test_a_role_claim_in_the_token_never_raises_the_role(hosted_supabase, claim) -> None:
    viewer_id = PEOPLE["view@pilot.test"][0]
    forged = _token(viewer_id, "view@pilot.test", role=claim, app_metadata={"role": claim})
    headers = {"Authorization": f"Bearer {forged}"}
    assert hosted_supabase.get("/api/me", headers=headers).json()["role"] == "viewer"
    assert hosted_supabase.get("/api/account/key", headers=headers).status_code == 403


def test_a_token_signed_by_another_key_or_expired_is_401(hosted_supabase) -> None:
    owner_id = PEOPLE["owner@pilot.test"][0]
    for forged in (
        _token(owner_id, "owner@pilot.test", signer=OTHER_KEY),
        _token(owner_id, "owner@pilot.test", exp=int(time.time()) - 3600),
    ):
        answer = hosted_supabase.get("/api/me", headers={"Authorization": f"Bearer {forged}"})
        assert answer.status_code == 401
        assert owner_id not in answer.text


def test_the_reminder_audit_line_names_the_supabase_user_and_never_an_address(
    hosted_supabase, caplog
) -> None:
    """C3 N3: the line said `user 0` for everyone signed in through Supabase. It now carries a
    stable label of the person (a hash of the sign-in id: not the id, not an email)."""
    from tests import postgres_support as pg

    if pg.server_url_for_tests() is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL: the reminder list lives in a server ledger")
    client = hosted_supabase
    owner = _auth(client, "owner@pilot.test")
    with caplog.at_level("DEBUG"):
        put = client.put(
            "/api/account/key/reminders", headers=owner, json={"addresses": ["boss@pilot.test"]}
        )
    assert put.status_code == 200, put.text
    messages = [r.getMessage() for r in caplog.records]
    lines = [m for m in messages if "reminder addresses changed" in m]
    assert len(lines) == 1
    label = lines[0].split(" by ")[1].split(" (")[0]
    assert label.startswith("user u-") and label != "user 0"
    assert PEOPLE["owner@pilot.test"][0] not in caplog.text  # not the id itself
    assert "pilot.test" not in caplog.text  # no email, no address
    again = [lines[0]]
    with caplog.at_level("DEBUG"):
        caplog.clear()
        client.put("/api/account/key/reminders", headers=owner, json={"addresses": []})
    assert again[0].split(" by ")[1].split(" (")[0] in caplog.text  # the same label next time


def test_the_password_service_is_built_once_and_a_sign_out_time_refuses_a_real_token(
    hosted_supabase,
) -> None:
    client = hosted_supabase
    container = client.app.state.container
    service = container.password_service()
    assert service is container.password_service() and service.team_ready is False
    headers = _auth(client, "view@pilot.test")
    user_id = PEOPLE["view@pilot.test"][0]
    org_id = container.memberships().for_user(user_id).org_id
    container.memberships().set_signed_in_after(user_id, org_id, int(time.time()) + 60)
    answer = client.get("/api/me", headers=headers)
    assert answer.status_code == 401 and answer.json()["code"] == "token_expired"
