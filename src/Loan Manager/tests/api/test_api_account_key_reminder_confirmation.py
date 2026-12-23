"""Q203: a new reminder address gets one confirmation email, and no reminder until it is confirmed.

Through the real Container, the real local provider, a throwaway server ledger (Postgres) and a
FAKE `smtplib.SMTP` that records what it was asked: nothing leaves this process. The code is read
from the recorded email, as the client's staff would read it.

- PUT /api/account/key/reminders           a new address is saved as waiting and gets ONE email
- POST /api/account/key/reminders/confirm  the owner types the code (once, 24 hours, 5 tries)
- POST /api/account/key/reminders/resend   a new code for a waiting address (one a minute)
"""

from __future__ import annotations

import logging
import re
import smtplib
from datetime import timedelta

import pytest
from loan_manager import config
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.security import hosted_key_state as hks
from sqlalchemy import text, update

from tests.api import test_api_account_key_reminders as _base
from tests.api.test_api_account_passwords import BOOKKEEPER, OWNER, VIEWER, _auth, _token

stack = _base.stack
hosted = _base.hosted
started = _base.started
needs_postgres = _base.needs_postgres
A1, A2, URL = _base.A1, _base.A2, _base.URL
A2_CLEAN = _base.A2_CLEAN
SENDER = "finhive.sender@gmail.com"
PASSWORD = "abcd efgh ijkl mnop"  # noqa: S105 - a made-up app password in a test


class FakeSMTP:
    """Records every message; `fail_login` makes it refuse the login, as Gmail can."""

    messages: list = []
    fail_login: Exception | None = None

    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        if FakeSMTP.fail_login is not None:
            raise FakeSMTP.fail_login

    def send_message(self, message):
        FakeSMTP.messages.append(message)


@pytest.fixture
def mail(monkeypatch):
    """Mail is set up on the server, and the SMTP connection is the fake."""
    from loan_manager.infrastructure.security import key_reminders

    FakeSMTP.messages = []
    FakeSMTP.fail_login = None
    monkeypatch.setattr(key_reminders.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv(config.SMTP_FROM_ENV, SENDER)
    monkeypatch.setenv(config.SMTP_PASSWORD_ENV, PASSWORD)
    return FakeSMTP


def _code(message) -> str:
    found = re.search(r"^ {4}(\S{8})$", message.get_content(), re.M)
    assert found, "the email carries no code"
    return found.group(1)


def _post(started, token: str, path: str, body: dict):
    return started.client().post(f"{URL}/{path}", headers=_auth(token), json=body)


def _confirm(started, token: str, address: str, code: str):
    return _post(started, token, "confirm", {"recipient": address, "code": code})


def _resend(started, token: str, address: str):
    return _post(started, token, "resend", {"recipient": address})


def _entries() -> list[dict]:
    return hks._entries(DatabaseSession.get_engine())


def _owner(started) -> str:
    return _token(started, OWNER)


@needs_postgres
def test_a_new_address_is_saved_as_waiting_and_gets_one_email_with_a_code(started, mail) -> None:
    got = _base._put(started, _owner(started), [A1])
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["addresses"] == [A1] and body["waiting"] == [A1]
    assert body["confirmation_mail"] == "sent" and body["code_valid_hours"] == 24
    [message] = mail.messages
    assert message["To"] == A1 and message["From"] == SENDER
    text_ = message.get_content()
    assert re.fullmatch(r"[A-HJKMNP-Z2-9]{8}", _code(message))
    assert "24 hours" in text_ and "http" not in text_  # says when it stops; no link to click
    assert "Security" not in text_ and "borrower" not in text_.lower()  # no ledger data


@needs_postgres
def test_saving_the_same_list_again_sends_no_second_email_and_keeps_the_state(
    started, mail
) -> None:
    token = _owner(started)
    _base._put(started, token, [A1])
    code = _code(mail.messages[0])
    assert _confirm(started, token, A1, code).status_code == 200
    again = _base._put(started, token, [A1, A2])
    assert again.json()["waiting"] == [A2_CLEAN] and again.json()["confirmation_mail"] == "sent"
    assert [m["To"] for m in mail.messages] == [A1, A2_CLEAN]  # one each, A1 not asked again
    same = _base._put(started, token, [A1, A2])
    assert same.json()["confirmation_mail"] == "none" and len(mail.messages) == 2


@needs_postgres
def test_no_reminder_goes_to_an_address_until_it_is_confirmed(started, mail) -> None:
    token = _owner(started)
    _base._put(started, token, [A1])
    code = _code(mail.messages[0])
    engine = DatabaseSession.get_engine()
    with engine.begin() as conn:  # the key is 2 days from its due date
        conn.execute(
            update(hks._T).values(rotated_on=started.container.clock.today() - timedelta(days=363))
        )
    mail.messages.clear()
    assert started.container.send_key_reminder() == "no_addresses"
    assert mail.messages == []  # nothing, not even to the waiting address
    assert _confirm(started, token, A1, code).status_code == 200
    assert started.container.send_key_reminder() == "sent"
    [reminder] = mail.messages
    assert reminder["To"] == A1 and "rotation" in reminder["Subject"]


@needs_postgres
def test_the_status_says_waiting_until_the_code_is_entered(started, mail) -> None:
    token = _owner(started)
    _base._put(started, token, [A1, A2])
    assert _base._get(started, token).json()["waiting"] == [A1, A2_CLEAN]
    code = _code(mail.messages[0])
    done = _confirm(started, token, A1, code)
    assert done.status_code == 200 and done.json()["waiting"] == [A2_CLEAN]
    assert done.json()["addresses"] == [A1, A2_CLEAN]
    assert _base._get(started, token).json()["waiting"] == [A2_CLEAN]


@needs_postgres
def test_a_wrong_code_is_one_fixed_400_and_five_wrong_tries_void_the_right_one(
    started, mail
) -> None:
    token = _owner(started)
    _base._put(started, token, [A1])
    right = _code(mail.messages[0])
    wrong = "ZZZZZZZZ" if right != "ZZZZZZZZ" else "YYYYYYYY"
    for _ in range(5):
        got = _confirm(started, token, A1, wrong)
        assert got.status_code == 400 and got.json()["code"] == "confirmation_failed"
        assert A1 not in got.text and wrong not in got.text
    assert _confirm(started, token, A1, right).status_code == 400  # void: needs a new code
    assert _base._get(started, token).json()["waiting"] == [A1]


@needs_postgres
def test_a_code_works_once(started, mail) -> None:
    token = _owner(started)
    _base._put(started, token, [A1])
    code = _code(mail.messages[0])
    assert _confirm(started, token, A1, code).status_code == 200
    again = _confirm(started, token, A1, code)
    assert again.status_code == 400 and again.json()["code"] == "confirmation_failed"


@needs_postgres
def test_a_code_stops_working_24_hours_after_it_was_sent(started, mail, monkeypatch) -> None:
    token = _owner(started)
    _base._put(started, token, [A1])
    code = _code(mail.messages[0])
    real = hks._now
    monkeypatch.setattr(hks, "_now", lambda: real() + timedelta(hours=24, minutes=1))
    assert _confirm(started, token, A1, code).status_code == 400
    monkeypatch.setattr(hks, "_now", lambda: real() + timedelta(hours=23))
    assert _confirm(started, token, A1, code).status_code == 200  # an expired try costs nothing


@needs_postgres
def test_the_code_is_stored_hashed_and_never_in_the_clear(started, mail) -> None:
    token = _owner(started)
    _base._put(started, token, [A1])
    code = _code(mail.messages[0])
    [entry] = _entries()
    assert entry["ok"] is False and re.fullmatch(r"[0-9a-f]{64}", entry["h"])
    assert code not in repr(entry)
    with DatabaseSession.get_engine().connect() as conn:
        raw = conn.execute(text("SELECT reminder_addresses_ct FROM hosted_key_state")).scalar()
    assert code.encode() not in raw and b"example.org" not in raw  # encrypted at rest


@needs_postgres
def test_resend_makes_a_new_code_and_the_old_one_stops_working(started, mail, monkeypatch) -> None:
    token = _owner(started)
    _base._put(started, token, [A1])
    first = _code(mail.messages[0])
    assert _resend(started, token, A1).status_code == 429  # one a minute
    assert _resend(started, token, A1).json()["code"] == "too_soon"
    real = hks._now
    monkeypatch.setattr(hks, "_now", lambda: real() + timedelta(seconds=61))
    sent = _resend(started, token, A1)
    assert sent.status_code == 200 and sent.json()["confirmation_mail"] == "sent"
    assert len(mail.messages) == 2
    second = _code(mail.messages[1])
    assert second != first
    assert _confirm(started, token, A1, first).status_code == 400
    assert _confirm(started, token, A1, second).status_code == 200


@needs_postgres
def test_resend_refuses_what_has_nothing_to_resend(started, mail, monkeypatch) -> None:
    token = _owner(started)
    _base._put(started, token, [A1])
    assert _resend(started, token, "other@example.org").status_code == 404
    assert _confirm(started, token, A1, _code(mail.messages[0])).status_code == 200
    done = _resend(started, token, A1)
    assert done.status_code == 409 and done.json()["code"] == "already_confirmed"
    monkeypatch.delenv(config.SMTP_FROM_ENV)
    _base._put(started, token, [A1, A2])  # saved as waiting, no mail can go
    none = _resend(started, token, A2)
    assert none.status_code == 409 and none.json()["code"] == "email_not_configured"


@needs_postgres
def test_without_mail_set_up_the_address_is_saved_as_waiting_and_says_so(
    started, monkeypatch
) -> None:
    monkeypatch.delenv(config.SMTP_FROM_ENV, raising=False)
    got = _base._put(started, _owner(started), [A1])
    assert got.status_code == 200
    assert got.json()["waiting"] == [A1] and got.json()["confirmation_mail"] == "not_configured"


@needs_postgres
def test_a_refused_mail_login_still_saves_the_address_and_the_owner_can_resend(
    started, mail, monkeypatch
) -> None:
    token = _owner(started)
    mail.fail_login = smtplib.SMTPAuthenticationError(535, b"no")
    got = _base._put(started, token, [A1])
    assert got.status_code == 200 and got.json()["confirmation_mail"] == "failed"
    assert got.json()["waiting"] == [A1]
    mail.fail_login = None
    real = hks._now
    monkeypatch.setattr(hks, "_now", lambda: real() + timedelta(seconds=61))
    assert _resend(started, token, A1).status_code == 200
    assert len(mail.messages) == 1


@needs_postgres
def test_the_owner_removes_a_waiting_address(started, mail) -> None:
    token = _owner(started)
    _base._put(started, token, [A1, A2])
    got = _base._put(started, token, [A2])
    assert got.json()["addresses"] == [A2_CLEAN] and got.json()["waiting"] == [A2_CLEAN]
    assert _base._put(started, token, []).json()["waiting"] == []
    assert _entries() == []


@needs_postgres
def test_an_address_saved_before_q203_counts_as_confirmed(started, mail) -> None:
    with DatabaseSession.get_engine().begin() as conn:  # the old shape: plain strings
        conn.execute(update(hks._T).values(reminder_addresses_ct=[A1]))
    body = _base._get(started, _owner(started)).json()
    assert body["addresses"] == [A1] and body["waiting"] == []
    assert hks.confirmed_addresses(DatabaseSession.get_engine()) == (A1,)


@needs_postgres
@pytest.mark.parametrize("email", [BOOKKEEPER, VIEWER])
def test_the_other_roles_cannot_confirm_or_resend(started, mail, email) -> None:
    owner = _owner(started)
    _base._put(started, owner, [A1])
    code = _code(mail.messages[0])
    token = _token(started, email)
    assert _confirm(started, token, A1, code).status_code == 403
    assert _resend(started, token, A1).status_code == 403
    assert _base._get(started, owner).json()["waiting"] == [A1]


@needs_postgres
def test_a_malformed_body_is_422_and_never_echoed(started, mail) -> None:
    token = _owner(started)
    for path, body in (
        ("confirm", {"recipient": A1}),
        ("confirm", {"recipient": A1, "code": "x" * 40}),
        ("resend", {"recipient": A1, "extra": 1}),
    ):
        got = _post(started, token, path, body)
        assert got.status_code == 422
        assert "example.org" not in got.text and "xxxx" not in got.text


@needs_postgres
def test_no_log_line_carries_an_address_a_code_or_the_password(started, mail, caplog) -> None:
    token = _owner(started)
    with caplog.at_level(logging.DEBUG):
        _base._put(started, token, [A1])
        code = _code(mail.messages[0])
        _confirm(started, token, A1, "ZZZZZZZZ")
        _confirm(started, token, A1, code)
        mail.fail_login = smtplib.SMTPAuthenticationError(535, PASSWORD.encode())
        _base._put(started, token, [A1, A2])
    everything = caplog.text
    for secret in ("example.org", "Example.org", code, PASSWORD, "abcd efgh", SENDER):
        assert secret not in everything
    assert "key reminder confirmation sent" in everything
    assert "key reminder address confirmed by user 1" in everything


@needs_postgres
def test_five_new_addresses_cannot_hold_the_request_past_the_send_budget(
    started, monkeypatch
) -> None:
    """C3 N9, the owner's side: each confirmation email is its own conversation, so the whole call
    has the same budget. An address not reached in time is `failed` and can be sent a new code."""
    from types import SimpleNamespace

    from loan_manager import container as container_module
    now = [0.0]
    monkeypatch.setattr(container_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    sent: list[str] = []

    class Slow:
        def send(self, recipients, subject, body) -> int:
            now[0] += 15.0  # each conversation takes 15 s
            sent.extend(recipients)
            return len(recipients)

    five = [f"person{n}@example.org" for n in range(5)]
    stored, outcome = started.container.set_key_reminder_addresses(five, mail_sender=Slow())
    assert stored == five and outcome == "failed"
    assert len(sent) == 2  # t=0 and t=15 start; t=30 is past the 20 s budget
    assert hks.waiting_addresses(DatabaseSession.get_engine()) == tuple(five)  # all saved
