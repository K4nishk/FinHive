"""Q226: add a member, the temporary password that must change, switch a member off and on."""

from __future__ import annotations

import logging
import threading

import pytest
from finhive_app.api.routers import account as account_routes
from finhive_app.infrastructure.auth.throttle import MAX_FAILURES

from tests.api.test_api_account_passwords import (
    BOOKKEEPER,
    OWNER,
    STRANGER,
    VIEWER,
    _auth,
    _signs_in,
    _token,
    stack,  # noqa: F401 - the fixture
)

NEW = "new.person@finhive.local"


def _add(stack, by=OWNER, email=NEW, role="viewer", current=None, token=None):
    return stack.client().post(
        "/api/account/team",
        headers=_auth(token or _token(stack, by)),
        json={"email": email, "role": role, "current_password": current or stack.passwords[by]},
    )


def _switch(stack, user_id, active, by=OWNER, token=None, current=None):
    return stack.client().post(
        f"/api/account/team/{user_id}/{'on' if active else 'off'}",
        headers=_auth(token or _token(stack, by)),
        json={"current_password": current or stack.passwords[by]},
    )


def test_the_owner_adds_a_member_and_sees_the_password_once(stack):  # noqa: F811
    got = _add(stack, role="bookkeeper")
    assert got.status_code == 201, got.text
    assert got.headers["cache-control"] == "no-store"
    assert _signs_in(stack, NEW, got.json()["password"])
    member = stack.container.memberships().for_user(stack.provider.user_id_for(NEW))
    assert (member.org_id, member.role.value, member.active) == ("org-1", "bookkeeper", True)


@pytest.mark.parametrize("by", [BOOKKEEPER, VIEWER])
def test_only_the_owner_adds(stack, by):  # noqa: F811
    assert _add(stack, by=by).status_code == 403
    assert stack.provider.user_id_for(NEW) is None


def test_no_one_adds_an_owner(stack):  # noqa: F811
    assert _add(stack, role="owner").status_code == 422
    assert stack.provider.user_id_for(NEW) is None


@pytest.mark.parametrize("email", [VIEWER, "  Viewer@FinHive.local ", STRANGER])
def test_an_email_that_exists_is_refused_and_nothing_changes(stack, email):  # noqa: F811
    before = stack.container.memberships().user_ids()
    got = _add(stack, email=email)
    assert got.status_code == 409 and got.json()["code"] == "email_exists"
    assert email.strip().lower() not in got.text.lower()
    assert sorted(stack.container.memberships().user_ids()) == sorted(before)


def test_adding_asks_for_my_own_password_and_counts_the_tries(stack):  # noqa: F811
    token = _token(stack, OWNER)
    codes = [
        _add(stack, token=token, current=f"wrong-password-{n}").status_code
        for n in range(MAX_FAILURES)
    ]
    assert codes == [400] * MAX_FAILURES
    assert _add(stack, token=token).status_code == 429
    assert stack.provider.user_id_for(NEW) is None


def test_a_failed_save_leaves_no_membership(stack, monkeypatch):  # noqa: F811
    token = _token(stack, OWNER)
    before = stack.container.memberships().user_ids()

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("finhive_app.infrastructure.auth.local_provider._write_private", broken)
    assert _add(stack, token=token).status_code == 500
    assert sorted(stack.container.memberships().user_ids()) == sorted(before)


def test_two_adds_at_the_same_moment_lose_no_account(stack):  # noqa: F811
    from finhive_app.infrastructure.auth.local_provider import LocalIdentityProvider

    first = stack.provider
    second = LocalIdentityProvider(first.accounts_file.parent, first._sessions)
    together = threading.Barrier(8)

    def add(n: int) -> None:
        together.wait()
        (first, second)[n % 2].add_account(f"p{n}@finhive.local", "a-long-password-1")

    threads = [threading.Thread(target=add, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert all(first.user_id_for(f"p{n}@finhive.local") for n in range(8))


# ---- the temporary password must change -------------------------------------------------------


def _first_sign_in(stack):  # noqa: F811
    temporary = _add(stack, role="bookkeeper").json()["password"]
    return temporary, _token(stack, NEW, temporary)


def test_a_temporary_password_opens_nothing_but_the_change(stack):  # noqa: F811
    from tests.security import test_api_owasp as owasp

    temporary, token = _first_sign_in(stack)
    client = stack.client()
    me = client.get("/api/me", headers=_auth(token))
    assert me.status_code == 200 and me.json()["must_change"] is True
    assert client.get("/api/account", headers=_auth(token)).status_code == 200
    allowed = {
        ("GET", "/api/me"),
        ("GET", "/api/account"),
        ("POST", "/api/account/password"),
        ("POST", "/api/account/password/saved"),
    }
    refused = 0
    for method, path in owasp._protected_routes(client.app):
        if (method, path) in allowed:
            continue
        got = owasp._send(client, method, path, _auth(token))
        assert got.status_code == 403, f"{method} {path}: {got.status_code}"
        assert got.json()["code"] in {"password_change_required", "forbidden"}, path
        refused += got.json()["code"] == "password_change_required"
        if refused > 60:  # under the body-request limit; every route shares one dependency
            break
    assert refused > 20


def test_after_the_change_the_member_is_let_in(stack):  # noqa: F811
    temporary, token = _first_sign_in(stack)
    mine = stack.client().post(
        "/api/account/password",
        headers=_auth(token),
        json={"current_password": temporary, "kind": "words"},
    ).json()["password"]
    stack.client().post("/api/account/password/saved", headers=_auth(token))
    fresh = _token(stack, NEW, mine)
    me = stack.client().get("/api/me", headers=_auth(fresh))
    assert me.json()["must_change"] is False
    assert stack.client().get("/api/securities", headers=_auth(fresh)).status_code == 200
    assert not _signs_in(stack, NEW, temporary)


def test_a_reset_password_must_change_too(stack):  # noqa: F811
    owner = _token(stack, OWNER)
    new = stack.client().post(
        f"/api/account/team/{stack.ids[VIEWER]}/password",
        headers=_auth(owner),
        json={"current_password": stack.passwords[OWNER]},
    ).json()["password"]
    token = _token(stack, VIEWER, new)
    got = stack.client().get("/api/securities", headers=_auth(token))
    assert got.status_code == 403 and got.json()["code"] == "password_change_required"


# ---- switch off and on ------------------------------------------------------------------------


def test_switching_off_ends_sessions_and_sign_in_answers_like_a_wrong_password(stack):  # noqa: F811
    signed = stack.client().post(
        "/api/auth/token", json={"email": VIEWER, "password": stack.passwords[VIEWER]}
    ).json()
    assert _switch(stack, stack.ids[VIEWER], False).status_code == 204
    client = stack.client()
    assert client.get("/api/me", headers=_auth(signed["access_token"])).status_code == 401
    again = client.post("/api/auth/refresh", json={"refresh_token": signed["refresh_token"]})
    assert again.status_code == 401
    off = client.post(
        "/api/auth/token", json={"email": VIEWER, "password": stack.passwords[VIEWER]}
    )
    wrong = client.post("/api/auth/token", json={"email": OWNER, "password": "wrong-password-1"})
    assert (off.status_code, off.json()) == (wrong.status_code, wrong.json())
    team = client.get("/api/account/team", headers=_auth(_token(stack, OWNER))).json()
    row = next(m for m in team["members"] if m["email"] == VIEWER)
    assert (row["active"], row["can_reset"], row["can_switch"]) == (False, False, True)

    assert _switch(stack, stack.ids[VIEWER], True).status_code == 204
    assert _signs_in(stack, VIEWER, stack.passwords[VIEWER])
    assert client.get("/api/me", headers=_auth(signed["access_token"])).status_code == 401


@pytest.mark.parametrize("by", [BOOKKEEPER, VIEWER])
def test_only_the_owner_switches(stack, by):  # noqa: F811
    assert _switch(stack, stack.ids[VIEWER], False, by=by).status_code == 403
    assert _signs_in(stack, VIEWER, stack.passwords[VIEWER])


def test_the_owner_is_never_switched_and_another_organisation_is_404(stack):  # noqa: F811
    own = _switch(stack, stack.ids[OWNER], False)
    assert own.status_code == 409 and own.json()["code"] == "not_switchable"
    assert _switch(stack, stack.ids[STRANGER], False).status_code == 404
    wrong = _switch(stack, stack.ids[VIEWER], False, current="wrong-password-9")
    assert wrong.status_code == 400
    assert _signs_in(stack, VIEWER, stack.passwords[VIEWER])


def test_another_sign_in_provider_refuses_add_and_switch(stack, monkeypatch):  # noqa: F811
    token = _token(stack, OWNER)
    monkeypatch.setattr(account_routes, "_local", lambda container: None)
    monkeypatch.setattr(stack.container, "password_service", lambda: None, raising=False)
    for got in (_add(stack, token=token), _switch(stack, stack.ids[VIEWER], False, token=token)):
        assert got.status_code == 409 and got.json()["code"] == "unsupported_provider"


def test_add_and_switch_write_audit_lines_with_numbers_only(stack, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    password = _add(stack).json()["password"]
    _switch(stack, stack.ids[VIEWER], False)
    _switch(stack, stack.ids[VIEWER], True)
    logged = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("httpx"))
    assert "team member 5 added as viewer by user 1" in logged
    assert "team member 3 switched off by user 1" in logged
    assert "team member 3 switched on by user 1" in logged
    for value in (password, NEW, VIEWER, stack.ids[VIEWER]):
        assert value not in logged
