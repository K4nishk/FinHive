"""Q230: the password and team routes with Supabase sign-in, against a fake `PasswordService`.

The container here is a small fake that follows `application/interfaces/identity.py`: nothing
leaves the process, no real project is called, and every person and password is made up.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from finhive_app.api.app import create_app, service_routers
from finhive_app.api.routers import account as account_routes
from finhive_app.application.interfaces.identity import (
    AccountMissingError,
    EmailRefusedError,
    EmailTakenError,
    InvalidCredentialsError,
    Membership,
    PasswordChangeUnknownError,
    PasswordRefusedError,
    Role,
    SignInServiceError,
    VerifiedIdentity,
)
from finhive_app.infrastructure.auth import passphrase
from finhive_app.infrastructure.auth.throttle import MAX_FAILURES

OWNER, BOOK, VIEW, STRANGER = (f"aaaaaaaa-0000-4000-8000-00000000000{n}" for n in range(1, 5))
EMAILS = {
    OWNER: "owner@pilot.test",
    BOOK: "book@pilot.test",
    VIEW: "view@pilot.test",
    STRANGER: "stranger@other.test",
}
NEW_ID = "bbbbbbbb-0000-4000-8000-000000000009"
NEW_EMAIL = "new.person@pilot.test"


class FakeService:
    """Supabase, as `PasswordService` describes it."""

    def __init__(self) -> None:
        self.team_ready = True
        self.passwords = {user_id: f"pw-of-{user_id[-1]}-made-up" for user_id in EMAILS}
        self.emails = dict(EMAILS)
        self.calls: list[str] = []
        self.fail: dict[str, Exception] = {}  # call name -> what it raises
        self.during = lambda name: None  # runs inside a call
        self.behind = 0  # seconds its clock is behind this computer's

    def now(self):
        return int(time.time()) - self.behind

    def _call(self, name: str) -> None:
        self.calls.append(name)
        self.during(name)
        if name in self.fail:
            raise self.fail[name]

    def password_is_right(self, user_id, email, password):
        self._call("password_is_right")
        assert self.emails[user_id] == email
        return self.passwords[user_id] == password

    def change_own_password(self, user_id, email, current, new):
        self._call("change_own_password")
        if self.passwords[user_id] != current:
            raise InvalidCredentialsError("wrong")
        self.passwords[user_id] = new

    def create_account(self, email, password):
        self._call("create_account")
        if email in self.emails.values():
            raise EmailTakenError("taken")
        self.emails[NEW_ID], self.passwords[NEW_ID] = email, password
        return NEW_ID

    def delete_account(self, user_id):
        self._call("delete_account")
        del self.emails[user_id], self.passwords[user_id]

    def set_password(self, user_id, password):
        self._call("set_password")
        self.passwords[user_id] = password

    def email_of(self, user_id):
        self._call("email_of")
        return self.emails.get(user_id)


class FakeMemberships:
    def __init__(self) -> None:
        self.rows = {
            user_id: Membership(user_id, org, "Org", role)
            for user_id, org, role in (
                (OWNER, "org-1", Role.OWNER),
                (BOOK, "org-1", Role.BOOKKEEPER),
                (VIEW, "org-1", Role.VIEWER),
                (STRANGER, "org-2", Role.VIEWER),
            )
        }
        self.broken: set[str] = set()

    def _write(self, name, user_id, org_id, **change):
        if name in self.broken:
            raise OSError("database is gone")
        assert self.rows[user_id].org_id == org_id
        self.rows[user_id] = replace(self.rows[user_id], **change)

    def for_user(self, user_id):
        return self.rows.get(user_id)

    def members_of(self, org_id):
        return [m for m in self.rows.values() if m.org_id == org_id]

    def add(self, membership):
        if "add" in self.broken:
            raise OSError("database is gone")
        self.rows[membership.user_id] = membership

    def remove(self, user_id, org_id):
        return self.rows.pop(user_id, None) is not None

    def set_active(self, user_id, org_id, active):
        self._write("set_active", user_id, org_id, active=active)

    def set_must_change(self, user_id, org_id, value):
        self._write("set_must_change", user_id, org_id, must_change_password=value)

    def set_signed_in_after(self, user_id, org_id, when):
        self._write("set_signed_in_after", user_id, org_id, signed_in_after=when)


@pytest.fixture
def stack(monkeypatch):
    service, memberships = FakeService(), FakeMemberships()
    # The token is the user id. Issued well ahead, so that no sign-out of a test refuses it.
    provider = SimpleNamespace(
        name="supabase",
        verify=lambda token: VerifiedIdentity(
            token, EMAILS[token], "supabase", int(time.time()) + 3600
        ),
    )
    container = SimpleNamespace(
        identity_provider=lambda: provider,
        memberships=lambda: memberships,
        password_service=lambda: service,
    )
    if not hasattr(passphrase, "is_generated"):  # built by the server lane of the same change
        monkeypatch.setattr(
            passphrase, "is_generated", lambda text: text.count(".") == 4, raising=False
        )
    app = create_app(container, extra_routers=service_routers())
    client = TestClient(app, raise_server_exceptions=False)

    def call(method, path, by=OWNER, **body):
        return client.request(
            method,
            f"/api/account{path}",
            headers={"Authorization": f"Bearer {by}"},
            json=body or None,
        )

    return SimpleNamespace(
        service=service, memberships=memberships, container=container, call=call,
        rows=memberships.rows,
    )


def _pw(stack, user_id=OWNER):
    return stack.service.passwords[user_id]


def _generated() -> str:
    return passphrase.generate_password("words")


def _save(stack, by=VIEW, current=None, new=None):
    return stack.call(
        "POST", "/password/saved", by,
        current_password=current or _pw(stack, by), new_password=new or _generated(),
    )


def _add(stack, email=NEW_EMAIL, current=None, by=OWNER):
    return stack.call(
        "POST", "/team", by, email=email, role="viewer", current_password=current or _pw(stack)
    )


def _reset(stack, user_id=VIEW, current=None, by=OWNER):
    return stack.call(
        "POST", f"/team/{user_id}/password", by, current_password=current or _pw(stack)
    )


def _switch(stack, user_id=VIEW, to="off", current=None, by=OWNER):
    return stack.call(
        "POST", f"/team/{user_id}/{to}", by, current_password=current or _pw(stack)
    )


def _is(answer, status, code):
    assert (answer.status_code, answer.json()["code"]) == (status, code), answer.text


# every route that checks the caller's own password -> the service call that checks it
CHECKED = {
    "change": lambda stack, current=None: stack.call(
        "POST", "/password", OWNER, current_password=current or _pw(stack)
    ),
    "saved": lambda stack, current=None: _save(stack, OWNER, current),
    "add": lambda stack, current=None: _add(stack, current=current),
    "reset": lambda stack, current=None: _reset(stack, current=current),
    "off": lambda stack, current=None: _switch(stack, current=current),
    "on": lambda stack, current=None: _switch(stack, to="on", current=current),
}


# ---- my account and my own change -------------------------------------------------------------


@pytest.mark.parametrize(("who", "number", "role"), [(OWNER, 1, "owner"), (VIEW, 3, "viewer")])
def test_my_account(stack, who, number, role):
    got = stack.call("GET", "", who)
    assert got.status_code == 200
    assert got.json() == {
        "user_number": number, "role": role, "pending_expires_at": None, "sign_in": "supabase",
    }


def test_asking_for_a_new_password_changes_nothing(stack):
    old, row = _pw(stack, VIEW), stack.rows[VIEW]
    got = stack.call("POST", "/password", VIEW, current_password=old)
    assert got.status_code == 200 and got.headers["cache-control"] == "no-store"
    assert passphrase.is_generated(got.json()["password"]) and got.json()["expires_at"] is None
    assert stack.service.calls == ["password_is_right"]
    assert _pw(stack, VIEW) == old and stack.rows[VIEW] == row


def test_saying_saved_makes_the_change_and_ends_the_sessions(stack):
    stack.rows[VIEW] = replace(stack.rows[VIEW], must_change_password=True)
    accepted = []
    stack.service.during = lambda name: accepted.append(stack.rows[VIEW].signed_in_after)
    new, before = _generated(), int(time.time())
    got = _save(stack, new=new)
    assert got.status_code == 204, got.text
    assert _pw(stack, VIEW) == new
    assert accepted == [None]  # signed out only after Supabase took the new password
    assert stack.rows[VIEW].signed_in_after >= before
    assert stack.rows[VIEW].must_change_password is False


def test_a_password_finhive_did_not_make_is_refused_before_supabase_is_asked(stack):
    _is(_save(stack, new="my-own-idea"), 409, "password_refused")
    assert stack.service.calls == []


def test_a_password_supabase_refuses_changes_nothing_and_is_not_a_wrong_try(stack):
    row = stack.rows[VIEW]
    stack.service.fail["change_own_password"] = PasswordRefusedError("same")
    for _ in range(MAX_FAILURES + 2):
        _is(_save(stack), 409, "password_refused")
    assert stack.rows[VIEW] == row


def test_saved_without_a_body_is_400(stack):
    _is(stack.call("POST", "/password/saved", VIEW), 400, "bad_request")
    assert stack.service.calls == []


@pytest.mark.parametrize("write", ["set_must_change", "set_signed_in_after"])
def test_a_failed_write_after_the_change_does_not_say_that_nothing_changed(stack, write, caplog):
    stack.rows[VIEW] = replace(stack.rows[VIEW], must_change_password=True)
    stack.memberships.broken = {write}
    new = _generated()
    got = _save(stack, new=new)
    _is(got, 500, "password_changed_unfinished")
    assert "is set" in got.json()["title"] and new not in got.text
    assert _pw(stack, VIEW) == new
    # the other write was still made
    done = stack.rows[VIEW]
    assert (done.signed_in_after is not None) == (write == "set_must_change")
    assert done.must_change_password is (write == "set_must_change")
    assert "password_change_unfinished" in caplog.text


@pytest.mark.parametrize("behind", [120, 0, -120])
@pytest.mark.parametrize("answer_lost", [False, True])
def test_the_sign_out_uses_the_services_clock_and_lets_a_fresh_token_in(
    stack, behind, answer_lost
):
    """With this server's clock ahead, a new sign-in was refused; behind, an old token lived on."""
    stack.service.behind = behind
    if answer_lost:
        stack.service.fail["change_own_password"] = PasswordChangeUnknownError("lost")
    start = stack.service.now()
    assert _save(stack).status_code == (503 if answer_lost else 204)
    issued = {"at": stack.service.now()}
    stack.container.identity_provider = lambda: SimpleNamespace(
        name="supabase",
        verify=lambda token: VerifiedIdentity(token, EMAILS[token], "supabase", issued["at"]),
    )
    assert stack.call("GET", "", VIEW).status_code == 200
    issued["at"] = start - 1
    _is(stack.call("GET", "", VIEW), 401, "token_expired")


# ---- the step-up: wrong passwords and outages -------------------------------------------------


@pytest.mark.parametrize("route", CHECKED)
def test_wrong_passwords_are_400_then_429_and_change_nothing(stack, route):
    rows = dict(stack.rows)
    for n in range(MAX_FAILURES):
        _is(CHECKED[route](stack, f"wrong-password-{n}"), 400, "wrong_password")
    locked = CHECKED[route](stack)  # the right one now, but locked out
    assert locked.status_code == 429 and int(locked.headers["retry-after"]) > 0
    assert len(stack.service.calls) == MAX_FAILURES  # Supabase is not asked again
    assert stack.rows == rows


@pytest.mark.parametrize("route", CHECKED)
def test_an_outage_is_503_and_never_counted(stack, route):
    rows = dict(stack.rows)
    down = {n: SignInServiceError("down") for n in ("password_is_right", "change_own_password")}
    stack.service.fail = dict(down)
    for _ in range(MAX_FAILURES + 2):
        _is(CHECKED[route](stack), 503, "signin_unavailable")
    assert stack.rows == rows
    stack.service.fail = {}
    assert CHECKED[route](stack).status_code < 300


@pytest.mark.parametrize("route", CHECKED)
def test_the_slot_limit_bounds_the_calls_to_supabase(stack, route, monkeypatch):
    monkeypatch.setattr(account_routes, "_OUTSIDE_SLOTS", threading.BoundedSemaphore(1))
    assert account_routes._OUTSIDE_SLOTS.acquire(blocking=False)
    assert CHECKED[route](stack).status_code == 429
    assert stack.service.calls == []
    account_routes._OUTSIDE_SLOTS.release()
    held = []

    def during(_name):
        held.append(not account_routes._OUTSIDE_SLOTS.acquire(blocking=False))

    stack.service.during = during
    assert CHECKED[route](stack).status_code < 300
    assert held and all(held)
    assert account_routes._OUTSIDE_SLOTS.acquire(blocking=False)  # and it was given back


def test_a_change_with_no_clear_answer_ends_the_old_sessions_and_is_503(stack, caplog):
    stack.service.fail["change_own_password"] = PasswordChangeUnknownError("lost")
    _is(CHECKED["saved"](stack), 503, "signin_unavailable")
    assert stack.rows[OWNER].signed_in_after is not None
    assert "no clear answer" in caplog.text


# ---- the team ---------------------------------------------------------------------------------


def test_the_team_with_the_admin_key(stack):
    stack.rows[BOOK] = replace(stack.rows[BOOK], active=False)
    got = stack.call("GET", "/team").json()
    assert got["can_add"] is True
    assert [
        (m["user_number"], m["email"], m["can_reset"], m["active"], m["can_switch"])
        for m in got["members"]
    ] == [
        (1, EMAILS[OWNER], False, True, False),
        (2, EMAILS[BOOK], False, False, True),
        (3, EMAILS[VIEW], True, True, True),
    ]


def test_the_team_without_the_admin_key(stack):
    stack.service.team_ready = False
    got = stack.call("GET", "/team").json()
    assert got["can_add"] is False
    assert [(m["email"], m["can_reset"], m["can_switch"]) for m in got["members"]] == [
        (EMAILS[OWNER], False, False), (None, False, True), (None, False, True),
    ]
    assert stack.service.calls == []


def test_one_unknown_email_is_null_and_the_others_are_read(stack):
    del stack.service.emails[BOOK]
    members = stack.call("GET", "/team").json()["members"]
    assert [m["email"] for m in members] == [EMAILS[OWNER], None, EMAILS[VIEW]]


def test_after_the_first_outage_no_more_emails_are_asked_for(stack):
    stack.service.fail["email_of"] = SignInServiceError("down")
    got = stack.call("GET", "/team")
    assert got.status_code == 200
    assert [m["email"] for m in got.json()["members"]] == [EMAILS[OWNER], None, None]
    assert stack.service.calls == ["email_of"]


@pytest.mark.parametrize("send", [_add, _reset, _switch])
def test_only_the_owner_manages_the_team(stack, send):
    _is(send(stack, by=BOOK), 403, "forbidden")
    _is(stack.call("GET", "/team", BOOK), 403, "forbidden")
    assert stack.service.calls == []


@pytest.mark.parametrize("send", [_add, _reset])
def test_without_the_admin_key_add_and_reset_are_409(stack, send):
    stack.service.team_ready = False
    rows = dict(stack.rows)
    _is(send(stack), 409, "team_key_missing")
    assert stack.rows == rows and stack.service.calls == []


def test_adding_a_member(stack):
    got = _add(stack, email="  New.Person@Pilot.test ")
    assert got.status_code == 201 and got.headers["cache-control"] == "no-store"
    assert stack.service.emails[NEW_ID] == NEW_EMAIL
    assert stack.service.passwords[NEW_ID] == got.json()["password"]
    assert stack.rows[NEW_ID] == Membership(
        NEW_ID, "org-1", "Org", Role.VIEWER, must_change_password=True
    )


def test_an_email_that_exists_is_409(stack):
    rows = dict(stack.rows)
    got = _add(stack, email=EMAILS[STRANGER])
    _is(got, 409, "email_exists")
    assert EMAILS[STRANGER] not in got.text and stack.rows == rows
    assert "delete_account" not in stack.service.calls  # never someone else's account


@pytest.mark.parametrize("email", ["", "no-at-sign", "two words@x.test", "a@b@c.test", "@x.test"])
def test_a_malformed_email_is_400_before_anything_is_asked(stack, email):
    got = stack.call(
        "POST", "/team", email=email, role="viewer", current_password=_pw(stack)
    )
    _is(got, 400, "invalid_address")
    assert stack.service.calls == []


def test_an_email_supabase_calls_malformed_is_400(stack):
    rows = dict(stack.rows)
    stack.service.fail["create_account"] = EmailRefusedError("format")
    got = _add(stack, email="a..b@pilot")
    _is(got, 400, "invalid_address")
    assert "a..b@pilot" not in got.text and stack.rows == rows


@pytest.mark.parametrize("delete_fails", [False, True])
def test_a_membership_that_fails_takes_the_account_back(stack, delete_fails, caplog):
    stack.memberships.broken = {"add"}
    if delete_fails:
        stack.service.fail["delete_account"] = SignInServiceError(f"{NEW_ID} {NEW_EMAIL}")
    assert _add(stack).status_code == 500
    assert NEW_ID not in stack.rows and "delete_account" in stack.service.calls
    assert (NEW_ID in stack.service.emails) is delete_fails
    assert ("member_add_not_undone" in caplog.text) is delete_fails
    assert NEW_ID not in caplog.text and NEW_EMAIL not in caplog.text


@pytest.mark.parametrize("send", [_reset, _switch])
def test_unknown_members_are_404_and_the_owner_is_never_touched(stack, send):
    _is(send(stack, STRANGER), 404, "not_found")
    _is(send(stack, "nobody-at-all"), 404, "not_found")
    _is(send(stack, OWNER), 409, "not_resettable" if send is _reset else "not_switchable")
    assert stack.service.calls == []


def test_switching_off_and_on_needs_no_admin_key_and_works_at_once(stack):
    stack.service.team_ready = False
    assert _switch(stack).status_code == 204
    _is(stack.call("GET", "", VIEW), 403, "no_membership")
    assert _switch(stack, to="on").status_code == 204
    assert stack.call("GET", "", VIEW).status_code == 200


# ---- reset ------------------------------------------------------------------------------------


def test_a_reset_signs_out_and_gates_before_supabase_changes_the_password(stack):
    seen = []

    def during(name):
        if name == "set_password":
            seen.append(stack.rows[VIEW])

    stack.service.during = during
    got = _reset(stack)
    assert got.status_code == 200 and got.json()["expires_at"] is None
    assert _pw(stack, VIEW) == got.json()["password"]
    assert seen[0].must_change_password and seen[0].signed_in_after is not None
    assert stack.rows[VIEW].must_change_password


@pytest.mark.parametrize("before", [False, True])
def test_a_refused_reset_puts_the_flag_back_as_it_was(stack, before):
    stack.rows[VIEW] = replace(stack.rows[VIEW], must_change_password=before)
    stack.service.fail["set_password"] = PasswordRefusedError("weak")
    _is(_reset(stack), 409, "password_refused")
    assert stack.rows[VIEW].must_change_password is before
    assert stack.rows[VIEW].signed_in_after is not None


@pytest.mark.parametrize("behind", [120, -120])
def test_a_reset_signs_out_by_the_services_clock(stack, behind):
    stack.service.behind = behind
    before = stack.service.now()
    assert _reset(stack).status_code == 200
    assert before <= stack.rows[VIEW].signed_in_after <= stack.service.now()


def test_a_reset_of_an_account_deleted_at_supabase_is_a_clear_404(stack):
    stack.service.fail["set_password"] = AccountMissingError("gone")
    _is(_reset(stack), 404, "account_missing")
    assert stack.rows[VIEW].must_change_password is False  # no password was given


def test_a_reset_with_no_answer_keeps_the_flag(stack):
    """The password may have changed at Supabase before the answer was lost (rule 15)."""
    stack.service.fail["set_password"] = SignInServiceError("timed out")
    _is(_reset(stack), 503, "signin_unavailable")
    assert stack.rows[VIEW].must_change_password


def test_a_reset_during_an_own_change_does_not_lose_the_flag(stack):
    """Without one change at a time, the own change would clear the reset's flag."""
    inside = []

    def during(name):
        if name == "change_own_password" and not inside:
            inside.append(None)
            inside[0] = _reset(stack)

    stack.service.during = during
    mine = _generated()
    assert _save(stack, new=mine).status_code == 204
    assert "set_password" not in stack.service.calls
    _is(inside[0], 429, "password_change_busy")
    assert _pw(stack, VIEW) == mine and not stack.rows[VIEW].must_change_password
    assert _reset(stack).status_code == 200  # free again
    assert stack.rows[VIEW].must_change_password


def test_an_own_change_during_a_reset_waits_its_turn(stack):
    inside = []

    def during(name):
        if name == "set_password":
            inside.append(_save(stack))

    stack.service.during = during
    got = _reset(stack)
    assert got.status_code == 200
    _is(inside[0], 429, "password_change_busy")  # not `rate_limited`: the password may change
    assert inside[0].headers["retry-after"] == "1"
    assert "change_own_password" not in stack.service.calls
    assert _pw(stack, VIEW) == got.json()["password"] and stack.rows[VIEW].must_change_password


def test_a_refused_reset_puts_back_the_flag_of_now_not_of_before_the_step_up(stack):
    """They finish their own change while Supabase checks the owner's password."""
    stack.rows[VIEW] = replace(stack.rows[VIEW], must_change_password=True)

    def during(name):
        if name == "password_is_right":
            stack.memberships.set_must_change(VIEW, "org-1", False)

    stack.service.during = during
    stack.service.fail["set_password"] = PasswordRefusedError("weak")
    _is(_reset(stack), 409, "password_refused")
    assert stack.rows[VIEW].must_change_password is False


# ---- what stays, and what is never said -------------------------------------------------------


def test_the_key_backup_stays_local_sign_in_only(stack):
    got = stack.call("POST", "/key/backup", current_password=_pw(stack))
    _is(got, 409, "unsupported_provider")


def test_a_provider_with_no_password_service_is_still_409(stack):
    stack.container.password_service = lambda: None
    for got in (
        stack.call("GET", ""), stack.call("GET", "/team"), stack.call("POST", "/password/saved"),
        _add(stack), _reset(stack), _switch(stack),
    ):
        _is(got, 409, "unsupported_provider")


def test_the_log_names_nobody(stack, caplog):
    caplog.set_level(logging.DEBUG)
    secrets = [*EMAILS, *EMAILS.values(), NEW_ID, NEW_EMAIL, *stack.service.passwords.values()]
    new, wrong = _generated(), "wrong-password-1"
    answers = [
        stack.call("POST", "/password", VIEW, current_password=wrong),
        _save(stack, current=wrong),
        _save(stack, new=new),
        _add(stack),
        _reset(stack),
        _switch(stack),
        _switch(stack, current=wrong),
    ]
    assert [a.status_code for a in answers] == [400, 400, 204, 201, 200, 204, 400]
    secrets += [wrong, new, *(a.json()["password"] for a in answers[3:5])]
    lines = [r.getMessage() for r in caplog.records if r.name == account_routes.logger.name]
    assert len(lines) == 7 and all("user u-" in line for line in lines)
    # httpx here is the test client itself, which logs the URL it calls
    everything = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith("httpx")
    )
    assert not [s for s in secrets if s in everything]
