"""/api/me through the real Container (lane E, #73).

OWASP API2 (authentication), API5 (function-level authorisation) and ASI03
(the role always comes from `memberships`, never from a token or a request).
"""

from __future__ import annotations

import secrets
import time
from typing import Annotated

import jwt
import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, require_role
from loan_manager.application.interfaces.identity import Membership, Principal, Role
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession

ORG = ("org-1", "Test Org")
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    provider = container.identity_provider()
    passwords, ids = {}, {}
    for role, email in EMAILS.items():
        passwords[role] = secrets.token_urlsafe(16)
        ids[role] = provider.add_account(email, passwords[role])
        container.memberships().add(Membership(ids[role], ORG[0], ORG[1], role, True))

    router = APIRouter(prefix="/api/_probe")

    @router.get("/owner")
    def owner_only(p: Annotated[Principal, Depends(require_role(Role.OWNER))]) -> dict:
        return {"ok": True}

    @router.get("/bookkeeper")
    def bookkeeper_up(p: Annotated[Principal, Depends(require_role(Role.BOOKKEEPER))]) -> dict:
        return {"ok": True}

    client = TestClient(
        create_app(container, extra_routers=(router,)), raise_server_exceptions=False
    )

    class Stack:
        pass

    s = Stack()
    s.container, s.provider, s.client, s.passwords, s.ids = (
        container,
        provider,
        client,
        passwords,
        ids,
    )
    s.token = lambda role: provider.sign_in(EMAILS[role], passwords[role]).access_token
    s.auth = lambda role: {"Authorization": f"Bearer {s.token(role)}"}
    yield s
    DatabaseSession.get_engine().dispose()


@pytest.mark.parametrize("role", list(Role))
def test_me_returns_each_roles_membership(stack, role):
    body = stack.client.get("/api/me", headers=stack.auth(role)).json()
    assert body["role"] == role.value
    assert body["user_id"] == stack.ids[role]
    assert (body["org_id"], body["org_name"]) == ORG


def test_missing_token_is_401(stack):
    r = stack.client.get("/api/me")
    assert r.status_code == 401 and r.json()["code"] == "invalid_token"


def test_bad_token_is_401(stack):
    r = stack.client.get("/api/me", headers={"Authorization": "Bearer nonsense"})
    assert r.status_code == 401 and r.json()["code"] == "invalid_token"


def test_tampered_token_is_401(stack):
    head, body, sig = stack.token(Role.OWNER).split(".")
    sig = ("A" if sig[0] != "A" else "B") + sig[1:]
    r = stack.client.get("/api/me", headers={"Authorization": f"Bearer {head}.{body}.{sig}"})
    assert r.status_code == 401


def test_expired_token_is_401_token_expired(stack):
    key = stack.provider._signing_key()
    token = jwt.encode(
        {
            "sub": stack.ids[Role.OWNER],
            "email": "x",
            "aud": "authenticated",
            "iss": "local",
            "iat": 1,
            "exp": 2,
        },
        key,
        algorithm="HS256",
    )
    r = stack.client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401 and r.json()["code"] == "token_expired"


def test_wrong_audience_token_is_401(stack):
    key = stack.provider._signing_key()
    token = jwt.encode(
        {
            "sub": stack.ids[Role.OWNER],
            "email": "x",
            "aud": "other",
            "iss": "local",
            "iat": 1,
            "exp": 4102444800,
        },
        key,
        algorithm="HS256",
    )
    r = stack.client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_refresh_token_reuse_is_refused(stack):
    from loan_manager.application.interfaces.identity import InvalidTokenError

    tokens = stack.provider.sign_in(EMAILS[Role.OWNER], stack.passwords[Role.OWNER])
    stack.provider.refresh(tokens.refresh_token)
    stack.provider._now = lambda: time.time() + 11  # past the 10 s reuse grace
    with pytest.raises(InvalidTokenError):
        stack.provider.refresh(tokens.refresh_token)


def test_valid_identity_without_membership_is_403(stack):
    uid = stack.provider.add_account("stranger@finhive.local", "x" * 16)
    token = stack.provider.sign_in("stranger@finhive.local", "x" * 16).access_token
    r = stack.client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403 and r.json()["code"] == "no_membership"
    assert uid


def test_deactivated_membership_is_403(stack):
    from loan_manager.infrastructure.auth.models import MembershipModel

    session = DatabaseSession.get_session()
    session.get(MembershipModel, (stack.ids[Role.VIEWER], ORG[0])).active = False
    session.commit()
    session.close()
    r = stack.client.get("/api/me", headers=stack.auth(Role.VIEWER))
    assert r.status_code == 403 and r.json()["code"] == "no_membership"


@pytest.mark.parametrize(
    "route,role,status",
    [
        ("owner", Role.OWNER, 200),
        ("owner", Role.BOOKKEEPER, 403),
        ("owner", Role.VIEWER, 403),
        ("bookkeeper", Role.OWNER, 200),
        ("bookkeeper", Role.BOOKKEEPER, 200),
        ("bookkeeper", Role.VIEWER, 403),
    ],
)
def test_require_role_refuses_lower_roles(stack, route, role, status):
    r = stack.client.get(f"/api/_probe/{route}", headers=stack.auth(role))
    assert r.status_code == status
    if status == 403:
        assert r.json()["code"] == "forbidden"


def test_a_role_claim_in_the_token_is_ignored(stack):
    """ASI03: a validly signed token that claims owner still gets the viewer's role."""
    key = stack.provider._signing_key()
    token = jwt.encode(
        {
            "sub": stack.ids[Role.VIEWER],
            "email": EMAILS[Role.VIEWER],
            "aud": "authenticated",
            "iss": "local",
            "iat": 1,
            "exp": 4102444800,
            "role": "owner",
            "app_metadata": {"role": "owner"},
            "user_role": "owner",
        },
        key,
        algorithm="HS256",
    )
    headers = {"Authorization": f"Bearer {token}"}
    assert stack.client.get("/api/me", headers=headers).json()["role"] == "viewer"
    assert stack.client.get("/api/_probe/owner", headers=headers).status_code == 403


def test_a_role_in_the_request_is_ignored(stack):
    """ASI03: headers and query fields cannot raise the role."""
    headers = {**stack.auth(Role.VIEWER), "X-Role": "owner", "X-User-Role": "owner"}
    r = stack.client.get("/api/me?role=owner", headers=headers)
    assert r.json()["role"] == "viewer"
    assert stack.client.get("/api/_probe/owner?role=owner", headers=headers).status_code == 403


def test_a_role_change_in_memberships_takes_effect_on_the_next_request(stack):
    headers = stack.auth(Role.VIEWER)
    assert stack.client.get("/api/me", headers=headers).json()["role"] == "viewer"
    stack.container.memberships().set_role(stack.ids[Role.VIEWER], ORG[0], Role.BOOKKEEPER)
    assert stack.client.get("/api/me", headers=headers).json()["role"] == "bookkeeper"


def test_container_picks_supabase_from_settings_only(tmp_path):
    import json

    config.SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.SETTINGS_FILE.write_text(
        json.dumps(
            {"auth": {"provider": "supabase", "supabase": {"url": "https://p.supabase.test"}}}
        )
    )
    import os

    os.environ["SUPABASE_ANON_KEY"] = "anon-test"
    try:
        assert Container().identity_provider().name == "supabase"
    finally:
        del os.environ["SUPABASE_ANON_KEY"]
