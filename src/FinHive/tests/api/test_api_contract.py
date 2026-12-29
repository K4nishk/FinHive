"""Wave 0 (#68): the FastAPI shape every API lane builds against (ARB D-19).

The OpenAPI snapshot is the inventory check (OWASP API9): a route added or
changed without updating tests/api/openapi.json fails here, in the same PR.
"""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from finhive_app.api.app import create_app, require_role, service_routers
from finhive_app.application.interfaces.identity import (
    InvalidTokenError,
    Membership,
    Principal,
    Role,
    TokenExpiredError,
    VerifiedIdentity,
)

SNAPSHOT = Path(__file__).with_name("openapi.json")


class _Provider:
    name = "local"

    def verify(self, token: str) -> VerifiedIdentity:
        if token == "expired":  # noqa: S105 - a fake token value in a test
            raise TokenExpiredError("expired")
        if token not in ("viewer", "owner"):
            raise InvalidTokenError("bad")
        return VerifiedIdentity(user_id=token, email=f"{token}@example.test", provider="local")


class _Members:
    def for_user(self, user_id: str) -> Membership | None:
        role = Role.OWNER if user_id == "owner" else Role.VIEWER
        return Membership(user_id=user_id, org_id="org1", org_name="Demo org", role=role)


def _client(extra=()) -> TestClient:
    container = SimpleNamespace(
        identity_provider=lambda: _Provider(), memberships=lambda: _Members()
    )
    app = create_app(container, extra_routers=(*service_routers(), *extra))
    return TestClient(app, raise_server_exceptions=False)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_openapi_matches_the_committed_snapshot():
    assert _client().get("/api/openapi.json").json() == json.loads(SNAPSHOT.read_text())


def test_health_needs_no_sign_in():
    response = _client().get("/api/admin/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({}, "invalid_token"),
        (_bearer("nope"), "invalid_token"),
        (_bearer("expired"), "token_expired"),
    ],
)
def test_me_refuses_a_missing_bad_or_expired_token_as_problem_json(headers, code):
    response = _client().get("/api/me", headers=headers)
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == code


def test_me_returns_the_role_from_memberships_not_from_the_token():
    response = _client().get("/api/me", headers=_bearer("viewer"))
    assert response.status_code == 200
    assert response.json() == {
        "user_id": "viewer",
        "org_id": "org1",
        "org_name": "Demo org",
        "role": "viewer",
        "features": [],
        "must_change": False,
    }


def test_require_role_refuses_a_lower_role_with_403_forbidden():
    router = APIRouter(prefix="/api/test")

    @router.get("/owner-only")
    def owner_only(principal: Annotated[Principal, Depends(require_role(Role.OWNER))]) -> dict:
        return {"role": principal.role.value}

    client = _client([router])
    refused = client.get("/api/test/owner-only", headers=_bearer("viewer"))
    assert refused.status_code == 403
    assert refused.json()["code"] == "forbidden"
    assert client.get("/api/test/owner-only", headers=_bearer("owner")).json() == {"role": "owner"}


def test_an_unhandled_error_returns_500_with_the_type_name_only():
    router = APIRouter(prefix="/api/test")

    @router.get("/boom")
    def boom() -> dict:
        raise ValueError("borrower ravi owes 100000")  # must never reach the body

    response = _client([router]).get("/api/test/boom")
    assert response.status_code == 500
    assert response.json()["detail"] == "ValueError"
    assert "ravi" not in response.text and "100000" not in response.text


def test_the_schema_holds_no_python_version_dependent_status_phrase():
    """FastAPI copies `http.HTTPStatus(code).phrase` into a response with no description of
    its own, and Python 3.13 renamed 422 from 'Unprocessable Entity' to 'Unprocessable
    Content'. Every error response here has a description of ours, so the committed snapshot is
    the same on every Python (the Windows launcher uses 3.13)."""
    document = _client().get("/api/openapi.json").json()
    assert "HTTPValidationError" not in document["components"]["schemas"]
    seen = 0
    for path, item in document["paths"].items():
        for method, operation in item.items():
            for code, response in operation["responses"].items():
                if not code.isdigit() or int(code) < 400:
                    continue
                seen += 1
                phrases = {
                    HTTPStatus(int(code)).phrase,
                    "Unprocessable Entity",
                    "Unprocessable Content",
                }
                assert response["description"] not in phrases, (
                    f"{method.upper()} {path} {code}: the description is a standard-library phrase"
                )
    assert seen >= 4  # the 401, 403 and 422 of /api/me, the 422 of health
