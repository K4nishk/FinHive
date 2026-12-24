"""Passwords and accounts at Supabase over httpx.MockTransport (no network, Q230)."""

from __future__ import annotations

import json
import logging

import httpx
import jwt
import pytest
from finhive_app.application.interfaces.identity import (
    AccountMissingError,
    EmailRefusedError,
    EmailTakenError,
    InvalidCredentialsError,
    PasswordChangeUnknownError,
    PasswordRefusedError,
    SignInServiceError,
    TeamKeyMissingError,
)
from finhive_app.infrastructure.auth.supabase_accounts import SupabasePasswordService

URL = "https://leaky-project.supabase.test"
ANON = "anon-fake-key"
ADMIN = "sb_secret_made-up-key"
UID = "aaaaaaaa-0000-4000-8000-000000000001"
OTHER_UID = "aaaaaaaa-0000-4000-8000-000000000002"
EMAIL = "person@pilot.test"
OLD, NEW = "made-up-old-password", "made-up-new-password"
TOKEN = "made-up-session-token"  # noqa: S105 - made up
LEAKS = ("leaky", ANON, ADMIN, UID, EMAIL, OLD, NEW, TOKEN)

SIGNED_IN = httpx.Response(200, json={"access_token": TOKEN, "user": {"id": UID}})
WRONG = httpx.Response(400, json={"error_code": "invalid_credentials", "msg": f"leaky {EMAIL}"})
SIGN_IN = ("POST", "/auth/v1/token")
LOGOUT = ("POST", "/auth/v1/logout")
CHANGE = ("PUT", "/auth/v1/user")
ACCOUNTS = "/auth/v1/admin/users"


class Fake:
    """Answers by (method, path); an exception is raised. Keeps every request."""

    def __init__(self, answers: dict, key: str | None = ADMIN, **more) -> None:
        self.answers = answers
        self.calls: list[httpx.Request] = []
        client = httpx.Client(transport=httpx.MockTransport(self._answer))
        self.service = SupabasePasswordService(URL + "/", ANON, key, client=client, **more)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        answer = self.answers.get((request.method, request.url.path), httpx.Response(204))
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer.status_code, content=answer.content)

    def seen(self) -> list[tuple[str, str]]:
        return [(r.method, r.url.path) for r in self.calls]


def _refusal(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"error_code": code, "msg": f"leaky {EMAIL} {NEW}"})


UNCLEAR = [
    httpx.ConnectError(f"leaky {EMAIL}"),
    httpx.ReadTimeout("leaky"),
    _refusal(429, "over_request_rate_limit"),
    httpx.Response(500, text="leaky"),
    httpx.Response(200, text="not json, leaky"),
    httpx.Response(200, json=["leaky"]),
    httpx.Response(302, headers={"location": "https://leaky.test"}),
    _refusal(400, "user_banned"),
]


def test_the_right_password_is_true_and_the_new_session_ends():
    fake = Fake({SIGN_IN: SIGNED_IN}, key=None)
    assert fake.service.password_is_right(UID, EMAIL, OLD) is True
    assert fake.seen() == [SIGN_IN, LOGOUT]
    sign_in, logout = fake.calls
    assert sign_in.url.params["grant_type"] == "password"
    assert json.loads(sign_in.content) == {"email": EMAIL, "password": OLD}
    assert sign_in.headers["apikey"] == ANON
    assert logout.url.params["scope"] == "local"  # the person's other sessions stay
    assert logout.headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize("end", [httpx.ConnectError("down"), httpx.Response(500)])
def test_ending_the_session_is_best_effort(end):
    fake = Fake({SIGN_IN: SIGNED_IN, LOGOUT: end})
    assert fake.service.password_is_right(UID, EMAIL, OLD) is True


@pytest.mark.parametrize("answer", [WRONG, httpx.Response(400, json={"error": "invalid_grant"})])
def test_only_the_clear_answer_is_a_wrong_password(answer):
    fake = Fake({SIGN_IN: answer})
    assert fake.service.password_is_right(UID, EMAIL, OLD) is False
    with pytest.raises(InvalidCredentialsError):
        fake.service.change_own_password(UID, EMAIL, OLD, NEW)
    assert CHANGE not in fake.seen()


@pytest.mark.parametrize(
    "answer",
    [
        *UNCLEAR,
        _refusal(401, "invalid_credentials"),
        httpx.Response(400, json={"error": "invalid_grant", "error_code": "email_not_confirmed"}),
        httpx.Response(200, json={"access_token": TOKEN}),
        httpx.Response(200, json={"user": {"id": UID}}),
    ],
)
def test_any_other_sign_in_answer_is_an_outage_never_a_wrong_password(answer):
    fake = Fake({SIGN_IN: answer})
    with pytest.raises(SignInServiceError):
        fake.service.password_is_right(UID, EMAIL, OLD)
    with pytest.raises(SignInServiceError):
        fake.service.change_own_password(UID, EMAIL, OLD, NEW)
    assert CHANGE not in fake.seen()


def test_another_persons_account_under_that_email_is_refused_and_its_session_ends():
    other = httpx.Response(200, json={"access_token": TOKEN, "user": {"id": OTHER_UID}})
    fake = Fake({SIGN_IN: other})
    with pytest.raises(SignInServiceError):
        fake.service.change_own_password(UID, EMAIL, OLD, NEW)
    assert fake.seen() == [SIGN_IN, LOGOUT]


def test_changing_the_own_password_uses_that_session_then_ends_all():
    fake = Fake({SIGN_IN: SIGNED_IN, CHANGE: httpx.Response(200, json={"id": UID})}, key=None)
    fake.service.change_own_password(UID, EMAIL, OLD, NEW)
    assert fake.seen() == [SIGN_IN, CHANGE, LOGOUT]
    change, logout = fake.calls[1:]
    assert json.loads(change.content) == {"password": NEW, "current_password": OLD}
    assert change.headers["apikey"] == ANON
    assert change.headers["authorization"] == f"Bearer {TOKEN}"
    assert logout.url.params["scope"] == "global"


def test_a_failed_last_sign_out_does_not_hide_a_change_that_was_made():
    changed = httpx.Response(200, json={"id": UID})
    fake = Fake({SIGN_IN: SIGNED_IN, CHANGE: changed, LOGOUT: httpx.Response(500)})
    fake.service.change_own_password(UID, EMAIL, OLD, NEW)


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (_refusal(422, "weak_password"), PasswordRefusedError),
        (_refusal(422, "same_password"), PasswordRefusedError),
        (_refusal(422, "something_new"), PasswordChangeUnknownError),
        (_refusal(401, "insufficient_aal"), PasswordRefusedError),  # a second factor is on
        (_refusal(401, "bad_jwt"), PasswordChangeUnknownError),
        (httpx.ConnectError("leaky"), PasswordChangeUnknownError),
    ],
)
def test_a_refused_change_says_why_and_ends_only_its_own_session(answer, error):
    fake = Fake({SIGN_IN: SIGNED_IN, CHANGE: answer})
    with pytest.raises(error):
        fake.service.change_own_password(UID, EMAIL, OLD, NEW)
    assert fake.seen()[-1] == LOGOUT and fake.calls[-1].url.params["scope"] == "local"


@pytest.mark.parametrize("key", [None, ""])
def test_without_the_admin_key_the_team_calls_send_nothing(key):
    fake = Fake({}, key=key)
    assert fake.service.team_ready is False
    for call in (
        lambda: fake.service.create_account(EMAIL, NEW),
        lambda: fake.service.delete_account(UID),
        lambda: fake.service.set_password(UID, NEW),
    ):
        with pytest.raises(TeamKeyMissingError):
            call()
    assert fake.service.email_of(UID) is None
    assert fake.calls == []


def test_the_team_calls_send_the_admin_key_both_ways():
    one = f"{ACCOUNTS}/{UID}"
    person = httpx.Response(200, json={"id": UID, "email": EMAIL})
    fake = Fake(
        {
            ("POST", ACCOUNTS): person,
            ("PUT", one): person,
            ("GET", one): person,
            ("DELETE", one): httpx.Response(200, json={}),
        }
    )
    assert fake.service.team_ready is True
    assert fake.service.create_account(EMAIL, NEW) == UID
    fake.service.set_password(UID, NEW)
    assert fake.service.email_of(UID) == EMAIL
    fake.service.delete_account(UID)
    assert fake.seen() == [("POST", ACCOUNTS), ("PUT", one), ("GET", one), ("DELETE", one)]
    for request in fake.calls:
        assert request.headers["apikey"] == ADMIN
        assert request.headers["authorization"] == f"Bearer {ADMIN}"
    made, reset = (json.loads(r.content) for r in fake.calls[:2])
    assert made == {"email": EMAIL, "password": NEW, "email_confirm": True}
    assert reset == {"password": NEW}


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (_refusal(422, "email_exists"), EmailTakenError),
        (_refusal(400, "validation_failed"), EmailRefusedError),
        (_refusal(422, "validation_failed"), EmailRefusedError),  # older versions
        (_refusal(400, "email_address_invalid"), EmailRefusedError),
        (httpx.Response(400, text="a proxy"), SignInServiceError),
        (_refusal(422, "weak_password"), PasswordRefusedError),
        (httpx.Response(200, json={"id": "../../x"}), SignInServiceError),
        *((answer, SignInServiceError) for answer in UNCLEAR),
    ],
)
def test_an_account_that_was_not_made(answer, error):
    with pytest.raises(error):
        Fake({("POST", ACCOUNTS): answer}).service.create_account(EMAIL, NEW)


def test_a_reset_that_is_refused_or_fails():
    path = ("PUT", f"{ACCOUNTS}/{UID}")
    with pytest.raises(PasswordRefusedError):
        Fake({path: _refusal(422, "weak_password")}).service.set_password(UID, NEW)
    with pytest.raises(SignInServiceError):
        Fake({path: httpx.Response(503)}).service.set_password(UID, NEW)
    with pytest.raises(AccountMissingError):  # deleted in the dashboard
        Fake({path: _refusal(404, "user_not_found")}).service.set_password(UID, NEW)
    with pytest.raises(SignInServiceError):  # not Supabase's own words: no verdict
        Fake({path: httpx.Response(404, text="leaky")}).service.set_password(UID, NEW)


@pytest.mark.parametrize("ahead", [300, -300])
def test_the_time_is_the_services_own_as_its_newest_token_says(ahead):
    here = [2_000_000_000.0]
    token = jwt.encode({"iat": here[0] + ahead}, "made-up-signing-secret-of-32-bytes!")
    signed_in = httpx.Response(200, json={"access_token": token, "user": {"id": UID}})
    fake = Fake({SIGN_IN: signed_in}, now=lambda: here[0])
    assert fake.service.now() == here[0]  # nothing known yet
    fake.service.password_is_right(UID, EMAIL, OLD)
    here[0] += 7
    assert fake.service.now() == here[0] + ahead


@pytest.mark.parametrize("claims", [{}, {"iat": "soon"}, {"iat": True}])
def test_a_token_that_does_not_say_the_time_changes_nothing(claims):
    token = jwt.encode(claims, "made-up-signing-secret-of-32-bytes!")
    signed_in = httpx.Response(200, json={"access_token": token, "user": {"id": UID}})
    fake = Fake({SIGN_IN: signed_in}, now=lambda: 2_000_000_000.0)
    assert fake.service.password_is_right(UID, EMAIL, OLD) is True
    assert fake.service.now() == 2_000_000_000


def test_the_email_of_a_deleted_account_is_none_and_an_outage_is_an_error():
    path = ("GET", f"{ACCOUNTS}/{UID}")
    assert Fake({path: _refusal(404, "user_not_found")}).service.email_of(UID) is None
    for answer in (httpx.Response(500), httpx.Response(200, text="leaky")):
        with pytest.raises(SignInServiceError):
            Fake({path: answer}).service.email_of(UID)


@pytest.mark.parametrize("bad", ["", "../settings", f"{UID}/factors", "user-1"])
def test_an_id_that_is_no_uuid_never_reaches_a_url(bad):
    fake = Fake({})
    for call in (
        lambda: fake.service.delete_account(bad),
        lambda: fake.service.set_password(bad, NEW),
        lambda: fake.service.email_of(bad),
    ):
        with pytest.raises(SignInServiceError):
            call()
    assert fake.calls == []


def test_nothing_secret_or_personal_is_in_an_error_a_log_or_the_repr(caplog):
    from finhive_app.infrastructure.logging.logger import setup_logging

    caplog.set_level(logging.INFO)
    caplog.set_level(logging.INFO, logger="httpx")  # it logs each URL; put back afterwards
    setup_logging()  # as the service starts
    one = f"{ACCOUNTS}/{UID}"
    for answer in [*UNCLEAR, WRONG, _refusal(422, "weak_password")]:
        fake = Fake({SIGN_IN: answer, ("POST", ACCOUNTS): answer, ("PUT", one): answer})
        for call in (
            lambda s=fake.service: s.change_own_password(UID, EMAIL, OLD, NEW),
            lambda s=fake.service: s.create_account(EMAIL, NEW),
            lambda s=fake.service: s.set_password(UID, NEW),
        ):
            with pytest.raises(Exception) as caught:  # noqa: PT011 - the text is what is tested
                call()
            assert not [leak for leak in LEAKS if leak in repr(caught.value)]
            assert caught.value.__suppress_context__ or caught.value.__context__ is None
    assert not [leak for leak in LEAKS if leak in caplog.text]
    assert not [leak for leak in LEAKS if leak in repr(fake.service)]
