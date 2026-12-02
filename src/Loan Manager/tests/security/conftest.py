"""Fixtures for the security suite: the real Container on a throwaway ledger and
the real FastAPI app, driven through TestClient (no socket, no network).

tests/conftest.py already redirects every data path to a temp dir for each test,
so nothing here can touch data/loans.db.
"""

from __future__ import annotations

import secrets
from types import SimpleNamespace

import jwt
import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession

ORG_A = ("org-a", "Org A")
ORG_B = ("org-b", "Org B")
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
OUTSIDER_EMAIL = "outsider@finhive.local"


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    provider = container.identity_provider()
    passwords: dict = {}
    ids: dict = {}
    for role, email in EMAILS.items():
        passwords[role] = secrets.token_urlsafe(16)
        ids[role] = provider.add_account(email, passwords[role])
        container.memberships().add(Membership(ids[role], ORG_A[0], ORG_A[1], role, True))
    # A second organisation, to show that one caller never sees or becomes the other.
    passwords["outsider"] = secrets.token_urlsafe(16)
    ids["outsider"] = provider.add_account(OUTSIDER_EMAIL, passwords["outsider"])
    container.memberships().add(Membership(ids["outsider"], ORG_B[0], ORG_B[1], Role.OWNER, True))

    def client(*extra: APIRouter) -> TestClient:
        return TestClient(
            create_app(container, extra_routers=tuple(extra)), raise_server_exceptions=False
        )

    def token(role) -> str:
        email = OUTSIDER_EMAIL if role == "outsider" else EMAILS[role]
        return provider.sign_in(email, passwords[role]).access_token

    def forged(**claims) -> str:
        """A token signed with the real local key, with these claims over valid ones."""
        base = {
            "sub": ids[Role.OWNER],
            "email": EMAILS[Role.OWNER],
            "aud": "authenticated",
            "iss": "local",
            "iat": 1,
            "exp": 4102444800,
        }
        base.update(claims)
        return jwt.encode(base, provider._signing_key(), algorithm="HS256")

    state = SimpleNamespace(
        container=container,
        provider=provider,
        passwords=passwords,
        ids=ids,
        client=client,
        token=token,
        forged=forged,
        auth=lambda role: {"Authorization": f"Bearer {token(role)}"},
    )
    yield state
    DatabaseSession.get_engine().dispose()
