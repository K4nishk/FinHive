"""The two sign-in rules a membership holds: signed out since, and must change (Q230)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from finhive_app.api.app import create_app, service_routers
from finhive_app.application.interfaces.identity import Membership, Role, VerifiedIdentity

RESET_AT = 1_800_000_000


def _get(path: str, *, issued_at=None, provider_says=None, **membership):
    provider = SimpleNamespace(
        name="supabase",
        verify=lambda _token: VerifiedIdentity("u1", "a@b.test", "supabase", issued_at),
    )
    if provider_says is not None:
        provider.must_change_password = lambda _user_id: provider_says
    member = Membership("u1", "o1", "Org", Role.OWNER, **membership)
    container = SimpleNamespace(
        identity_provider=lambda: provider,
        memberships=lambda: SimpleNamespace(for_user=lambda _user_id: member),
        password_service=lambda: None,
    )
    app = create_app(container, extra_routers=service_routers())
    client = TestClient(app, raise_server_exceptions=False)
    return client.get(path, headers={"Authorization": "Bearer made-up"})


@pytest.mark.parametrize("issued_at", [None, 0, RESET_AT - 1])
def test_a_token_from_before_the_sign_out_is_refused(issued_at):
    answer = _get("/api/me", issued_at=issued_at, signed_in_after=RESET_AT)
    assert answer.status_code == 401 and answer.json()["code"] == "token_expired"


@pytest.mark.parametrize(
    ("issued_at", "after"), [(RESET_AT, RESET_AT), (RESET_AT + 1, RESET_AT), (None, None)]
)
def test_a_newer_token_or_no_sign_out_is_let_in(issued_at, after):
    assert _get("/api/me", issued_at=issued_at, signed_in_after=after).status_code == 200


def test_someone_switched_off_is_still_no_membership():
    answer = _get("/api/me", active=False, signed_in_after=RESET_AT)
    assert answer.status_code == 403 and answer.json()["code"] == "no_membership"


@pytest.mark.parametrize(
    ("provider_says", "flag", "must"),
    [(None, False, False), (None, True, True), (False, True, True), (True, False, True)],
)
def test_must_change_comes_from_the_provider_or_the_membership(provider_says, flag, must):
    rules = {"provider_says": provider_says, "must_change_password": flag}
    me = _get("/api/me", **rules)
    assert me.status_code == 200 and me.json()["must_change"] is must
    refused = _get("/api/account/team", **rules)
    assert (refused.status_code == 403) is must
    if must:
        assert refused.json()["code"] == "password_change_required"
