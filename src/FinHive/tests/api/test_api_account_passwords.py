"""Lane W-ACCT: the Account settings routes for passwords (Q134 to Q138, Q145, Q150, Q152, Q153).

- GET  /api/account                       who am I here: user number, role, a pending password
- POST /api/account/password              my own change: a generated password, pending (Q136)
- POST /api/account/password/saved        "I saved it": its first sign-in makes it current
- GET  /api/account/team                  owner: the team, and who can be reset
- POST /api/account/team/{user_id}/password  owner: an immediate reset (Q153)

Through the real Container, the real local provider and a throwaway ledger, driven by
TestClient, as `test_api_auth.py`.
"""

from __future__ import annotations

import logging
import secrets
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.container import Container
from finhive_app.infrastructure import single_instance
from finhive_app.infrastructure.auth import passphrase
from finhive_app.infrastructure.auth.throttle import MAX_FAILURES
from finhive_app.infrastructure.database.session import DatabaseSession

OWNER = "owner@finhive.local"
BOOKKEEPER = "bookkeeper@finhive.local"
VIEWER = "viewer@finhive.local"
STRANGER = "stranger@finhive.local"  # an account in another organisation


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    provider = container.identity_provider()
    clock = SimpleNamespace(offset=0)
    provider._now = lambda: time.time() + clock.offset
    passwords = {e: secrets.token_urlsafe(16) for e in (OWNER, BOOKKEEPER, VIEWER, STRANGER)}
    ids = {}
    for email, role, org in (
        (OWNER, Role.OWNER, "org-1"),
        (BOOKKEEPER, Role.BOOKKEEPER, "org-1"),
        (VIEWER, Role.VIEWER, "org-1"),
        (STRANGER, Role.VIEWER, "org-2"),
    ):
        ids[email] = provider.add_account(email, passwords[email])
        container.memberships().add(Membership(ids[email], org, "Org", role, True))
    app = create_app(container, extra_routers=service_routers())
    # This process holds its single-instance slot, as `main`, `web_service` and the headless
    # lifespan do: a process with no slot refuses a rotation (review N1, fails closed).
    single_instance.claim_for_process(config.DATA_DIR)

    def client() -> TestClient:
        return TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 50000))

    yield SimpleNamespace(
        container=container, provider=provider, clock=clock, passwords=passwords, ids=ids,
        client=client,
    )
    single_instance.release_for_process()
    container.shutdown()


def _token(stack, email: str, password: str | None = None) -> str:
    got = stack.client().post(
        "/api/auth/token", json={"email": email, "password": password or stack.passwords[email]}
    )
    assert got.status_code == 200, got.text
    return got.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _change(stack, email: str, token: str, kind: str = "words", current: str | None = None):
    return stack.client().post(
        "/api/account/password",
        headers=_auth(token),
        json={"current_password": current or stack.passwords[email], "kind": kind},
    )


def _signs_in(stack, email: str, password: str) -> bool:
    got = stack.client().post("/api/auth/token", json={"email": email, "password": password})
    return got.status_code == 200


# ---- my account -------------------------------------------------------------------------------


def test_my_account_says_my_number_role_and_nothing_pending(stack):
    got = stack.client().get("/api/account", headers=_auth(_token(stack, BOOKKEEPER)))
    assert got.status_code == 200
    assert got.json() == {"user_number": 2, "role": "bookkeeper", "pending_expires_at": None}


def test_my_own_change_gives_a_five_word_password_that_waits_until_saved_and_used(stack):
    token = _token(stack, VIEWER)
    got = _change(stack, VIEWER, token)
    assert got.status_code == 200, got.text
    new = got.json()["password"]
    assert len(new.split(passphrase.SEPARATOR)) == 5
    assert got.headers["cache-control"] == "no-store"
    pending = stack.client().get("/api/account", headers=_auth(token)).json()
    assert pending["pending_expires_at"] == got.json()["expires_at"]

    assert _signs_in(stack, VIEWER, stack.passwords[VIEWER])  # the old one still works
    assert not _signs_in(stack, VIEWER, new)  # not confirmed as saved yet
    saved = stack.client().post("/api/account/password/saved", headers=_auth(token))
    assert saved.status_code == 204
    assert _signs_in(stack, VIEWER, new)  # its first sign-in makes it current
    assert not _signs_in(stack, VIEWER, stack.passwords[VIEWER])
    assert stack.client().get("/api/me", headers=_auth(token)).status_code == 401  # signed out


def test_the_random_option_gives_24_characters(stack):
    got = _change(stack, VIEWER, _token(stack, VIEWER), kind="random")
    assert got.status_code == 200
    assert len(got.json()["password"]) == 24


def test_a_wrong_current_password_is_400_not_a_lost_session_and_starts_nothing(stack):
    token = _token(stack, VIEWER)
    got = _change(stack, VIEWER, token, current="not-my-password-at-all")
    assert got.status_code == 400
    assert got.json()["code"] == "wrong_password"
    assert "not-my-password-at-all" not in got.text
    me = stack.client().get("/api/account", headers=_auth(token)).json()
    assert me["pending_expires_at"] is None


def test_wrong_current_passwords_are_counted_like_failed_sign_ins(stack):
    token = _token(stack, VIEWER)
    codes = [
        _change(stack, VIEWER, token, current=f"wrong-password-{n}").status_code
        for n in range(MAX_FAILURES + 1)
    ]
    assert codes[:MAX_FAILURES] == [400] * MAX_FAILURES
    assert codes[MAX_FAILURES] == 429


def test_saved_with_nothing_pending_is_409(stack):
    got = stack.client().post("/api/account/password/saved", headers=_auth(_token(stack, VIEWER)))
    assert got.status_code == 409
    assert got.json()["code"] == "nothing_pending"


def test_an_unknown_kind_is_422(stack):
    assert _change(stack, VIEWER, _token(stack, VIEWER), kind="pin").status_code == 422


def test_password_routes_need_a_sign_in(stack):
    client = stack.client()
    assert client.get("/api/account").status_code == 401
    assert client.post(
        "/api/account/password", json={"current_password": "x", "kind": "words"}
    ).status_code == 401
    assert client.post("/api/account/password/saved").status_code == 401


def test_another_sign_in_provider_is_refused_plainly(stack, monkeypatch):
    token = _token(stack, VIEWER)
    local = stack.container.identity_provider()

    class Other:
        name = "supabase"

        def verify(self, access_token):
            return local.verify(access_token)

    monkeypatch.setattr(stack.container, "identity_provider", lambda: Other())
    monkeypatch.setattr(stack.container, "password_service", lambda: None, raising=False)
    got = _change(stack, VIEWER, token)
    assert got.status_code == 409
    assert got.json()["code"] == "unsupported_provider"


# ---- the team (owner) -------------------------------------------------------------------------


def test_the_owner_sees_the_team_of_their_organisation_and_who_can_be_reset(stack):
    got = stack.client().get("/api/account/team", headers=_auth(_token(stack, OWNER)))
    assert got.status_code == 200
    members = got.json()["members"]
    assert [(m["email"], m["role"], m["can_reset"]) for m in members] == [
        (OWNER, "owner", False),
        (BOOKKEEPER, "bookkeeper", True),
        (VIEWER, "viewer", True),
    ]
    assert [m["user_number"] for m in members] == [1, 2, 3]


@pytest.mark.parametrize("email", [BOOKKEEPER, VIEWER])
def test_only_the_owner_sees_the_team(stack, email):
    got = stack.client().get("/api/account/team", headers=_auth(_token(stack, email)))
    assert got.status_code == 403


def test_an_owner_reset_is_immediate_and_ends_the_users_sessions(stack):
    bookkeeper = _token(stack, BOOKKEEPER)
    got = stack.client().post(
        f"/api/account/team/{stack.ids[BOOKKEEPER]}/password",
        headers=_auth(_token(stack, OWNER)),
        json={"current_password": stack.passwords[OWNER], "kind": "words"},
    )
    assert got.status_code == 200, got.text
    new = got.json()["password"]
    assert got.json()["expires_at"] is None  # nothing pending: it is current now
    assert stack.client().get("/api/me", headers=_auth(bookkeeper)).status_code == 401
    assert not _signs_in(stack, BOOKKEEPER, stack.passwords[BOOKKEEPER])
    assert _signs_in(stack, BOOKKEEPER, new)


@pytest.mark.parametrize("email", [BOOKKEEPER, VIEWER])
def test_only_the_owner_resets(stack, email):
    got = stack.client().post(
        f"/api/account/team/{stack.ids[VIEWER]}/password",
        headers=_auth(_token(stack, email)),
        json={"kind": "words"},
    )
    assert got.status_code == 403
    assert _signs_in(stack, VIEWER, stack.passwords[VIEWER])


def test_the_owners_own_password_is_not_reset_from_the_team(stack):
    got = stack.client().post(
        f"/api/account/team/{stack.ids[OWNER]}/password",
        headers=_auth(_token(stack, OWNER)),
        json={"current_password": stack.passwords[OWNER], "kind": "words"},
    )
    assert got.status_code == 409
    assert got.json()["code"] == "not_resettable"
    assert _signs_in(stack, OWNER, stack.passwords[OWNER])


@pytest.mark.parametrize("target", ["no-such-user", "stranger"])
def test_a_user_outside_the_owners_organisation_is_404(stack, target):
    user_id = stack.ids[STRANGER] if target == "stranger" else target
    got = stack.client().post(
        f"/api/account/team/{user_id}/password",
        headers=_auth(_token(stack, OWNER)),
        json={"current_password": stack.passwords[OWNER], "kind": "words"},
    )
    assert got.status_code == 404
    assert _signs_in(stack, STRANGER, stack.passwords[STRANGER])


# ---- step-up: the owner's own password before a reset (Q182, review Q-A, probe P4) ----------


def _reset(stack, email: str, body: dict, token: str | None = None):
    return stack.client().post(
        f"/api/account/team/{stack.ids[email]}/password",
        headers=_auth(token or _token(stack, OWNER)),
        json=body,
    )


@pytest.mark.parametrize("body", [{}, {"kind": "words"}, {"current_password": ""}])
def test_an_owner_reset_without_the_owners_password_is_refused(stack, body):
    """Probe P4: the owner's token alone reset the bookkeeper's password. Q182: no more."""
    got = _reset(stack, BOOKKEEPER, body)
    assert got.status_code == 422
    assert "password" not in got.json()  # no new password was made
    assert _signs_in(stack, BOOKKEEPER, stack.passwords[BOOKKEEPER])


def test_a_wrong_owner_password_refuses_the_reset_with_400_and_a_valueless_audit_line(
    stack, caplog
):
    caplog.set_level(logging.DEBUG)
    got = _reset(stack, BOOKKEEPER, {"current_password": "not-the-owners-password"})
    assert got.status_code == 400
    assert got.json()["code"] == "wrong_password"
    assert "password" not in got.json()  # no new password was made
    assert "not-the-owners-password" not in got.text
    assert _signs_in(stack, BOOKKEEPER, stack.passwords[BOOKKEEPER])  # nothing was reset
    logged = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("httpx"))
    assert "password reset refused for user 1: wrong password" in logged
    assert "not-the-owners-password" not in logged


def test_wrong_owner_passwords_on_a_reset_are_counted_like_failed_sign_ins(stack):
    token = _token(stack, OWNER)  # signed in once: the lock-out also stops a new sign-in
    codes = [
        _reset(stack, VIEWER, {"current_password": f"wrong-password-{n}"}, token).status_code
        for n in range(MAX_FAILURES)
    ]
    assert codes == [400] * MAX_FAILURES
    right = _reset(stack, VIEWER, {"current_password": stack.passwords[OWNER]}, token)
    assert right.status_code == 429  # locked out, even with the right password
    # Nothing was reset (asked of the provider: this client's sign-ins are locked out too).
    assert stack.provider.check_password(stack.ids[VIEWER], stack.passwords[VIEWER])


# ---- no secret in a log or an error body (rule 9, Q137, Q150) --------------------------------


def test_no_password_email_or_user_id_reaches_the_log(stack, caplog):
    caplog.set_level(logging.DEBUG)
    owner = _token(stack, OWNER)
    viewer = _token(stack, VIEWER)
    made = _change(stack, VIEWER, viewer).json()["password"]
    stack.client().post("/api/account/password/saved", headers=_auth(viewer))
    assert _signs_in(stack, VIEWER, made)
    _change(stack, BOOKKEEPER, _token(stack, BOOKKEEPER), current="wrong-password-xyz")
    reset = stack.client().post(
        f"/api/account/team/{stack.ids[BOOKKEEPER]}/password",
        headers=_auth(owner),
        json={"current_password": stack.passwords[OWNER], "kind": "random"},
    ).json()["password"]

    # The test's own HTTP client logs each URL (`httpx`/`httpx2`); the app serves with no access
    # log (`embedded_api.server_config`: access_log=False).
    logged = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith("httpx")
    )
    assert "password changed by user 3" in logged
    assert "password reset for user 2 by owner" in logged
    secrets_ = [made, reset, "wrong-password-xyz", *stack.passwords.values()]
    for value in [*secrets_, *stack.ids.values(), OWNER, BOOKKEEPER, VIEWER]:
        assert value not in logged
