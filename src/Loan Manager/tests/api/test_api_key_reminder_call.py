"""Lane KEYDUE item 4 (Q199): the daily Cloud Scheduler call sends the key rotation reminder.

`POST /api/internal/purge` (the OIDC-signed call) also runs the reminder check: at most one email
per stage per due date, to the owner's addresses, by Gmail SMTP. Here the verifier and the mail
sender are fakes, so no token is checked and no mail leaves; the ledger is real (Postgres tests
run when `FINHIVE_TEST_POSTGRES_URL` is set).
"""

from __future__ import annotations

import base64
import logging
from datetime import date, timedelta

import jwt
import pytest
from loan_manager import config
from loan_manager.api import purge_endpoint
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.security import hosted_key_state as hks
from loan_manager.infrastructure.security import key_reminders
from sqlalchemy import select, update

from tests import postgres_support as pg
from tests.api import test_api_account_passwords as _passwords

stack = _passwords.stack
KEY = base64.b64encode(b"\x74" * 32).decode()
PATH = purge_endpoint.PURGE_PATH
AUDIENCE = "https://finhive-pilot.example.run.app"
CALLER = "scheduler@finhive-pilot.iam.example"
A1, A2 = "owner@example.org", "client.finance@example.org"
TODAY = date.today()
RUNBOOK = 'docs/security/key-rotation.md, section "A hosted ledger"'

needs_postgres = pytest.mark.skipif(
    pg.server_url_for_tests() is None,
    reason="needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)",
)


class FakeSender:
    def __init__(self, fail: Exception | None = None) -> None:
        self.sent: list[tuple[tuple[str, ...], str, str]] = []
        self.fail = fail

    def send(self, recipients, subject, body) -> int:
        if self.fail is not None:
            raise self.fail
        self.sent.append((tuple(recipients), subject, body))
        return len(recipients)


@pytest.fixture
def hosted(monkeypatch):
    """Hosted settings, the purge caller and the key in the environment, no mail password.
    Request it BEFORE `stack`: the app reads hosted mode when it is built."""
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
    monkeypatch.setenv(config.PROXY_KEY_ENV, "k" * 20)
    monkeypatch.setenv(config.PURGE_AUDIENCE_ENV, AUDIENCE)
    monkeypatch.setenv(config.PURGE_CALLER_ENV, CALLER)
    monkeypatch.delenv(config.GO_LIVE_ENV, raising=False)
    monkeypatch.delenv(config.SMTP_FROM_ENV, raising=False)
    monkeypatch.delenv(config.SMTP_PASSWORD_ENV, raising=False)
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", KEY)


@pytest.fixture
def call(hosted, stack):
    """`call(token="t")`: the scheduler's POST, with a verifier that accepts the right caller."""
    stack.container.get_key_ring()
    stack.container.upgrade_ledger()
    stack.container.start_hosted_key_state()
    client = stack.client()
    app = client.app
    app.state.oidc_verifier = lambda token, audience: {"email": CALLER, "email_verified": True}
    app.state.key_reminder_sender = FakeSender()

    def post(token: str | None = "t", **over):  # noqa: S107 - a fake token in a test
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if "verifier" in over:
            app.state.oidc_verifier = over["verifier"]
        return client.post(PATH, headers=headers)

    post.app = app
    post.sender = lambda: app.state.key_reminder_sender
    return post


def _days_left(days: int) -> None:
    """Make the key `days` days from due (negative: overdue) by moving its rotation date."""
    rotated = TODAY - timedelta(days=365 - days)
    with DatabaseSession.get_engine().begin() as conn:
        conn.execute(update(hks._T).values(rotated_on=rotated))


def _on_the_day(stack, days_left: int) -> None:
    """Let days pass: the due date stays, the container's clock moves to `days_left` before it."""
    due = hks.read(DatabaseSession.get_engine()).due_on
    stack.container.clock = FixedClock(due - timedelta(days=days_left))


def _addresses(stack, *addresses: str) -> None:
    """The owner's list, every address already confirmed (Q203: the confirmation step is tested
    in test_api_account_key_reminder_confirmation.py; here the call is what is under test)."""
    engine, today = DatabaseSession.get_engine(), stack.container.clock.today()
    hks.set_addresses(engine, list(addresses), today=today)


def _sent_stages() -> tuple[str, ...]:
    with DatabaseSession.get_engine().connect() as conn:
        raw = conn.execute(select(hks._T.c.reminders_sent)).scalar()
    return hks._split(raw or "")


@needs_postgres
def test_the_scheduler_call_sends_one_reminder_to_the_owners_addresses(call, stack):
    _addresses(stack, A1, A2)
    _days_left(7)
    got = call()
    assert got.status_code == 200 and got.json()["key_reminder"] == "sent"
    (recipients, subject, body) = call.sender().sent[0]
    assert recipients == (A1, A2)
    assert "7 days" in subject
    assert RUNBOOK in body and A1 not in body and A2 not in body
    assert _sent_stages() == ("due_30", "due_7")


@needs_postgres
def test_a_second_call_the_same_day_sends_nothing_more(call, stack):
    _addresses(stack, A1)
    _days_left(30)
    assert call().json()["key_reminder"] == "sent"
    assert call().json()["key_reminder"] == "already_sent"
    assert call().json()["key_reminder"] == "already_sent"
    assert len(call.sender().sent) == 1


@needs_postgres
def test_it_sends_at_30_7_2_days_and_when_overdue_once_each(call, stack):
    _addresses(stack, A1)
    outcomes = []
    for left in (45, 31, 30, 29, 10, 7, 6, 3, 2, 1, 0, -1, -2, -40):
        _on_the_day(stack, left)
        outcomes.append(call().json()["key_reminder"])
    assert outcomes == [
        "not_due", "not_due", "sent", "already_sent", "already_sent", "sent", "already_sent",
        "already_sent", "sent", "already_sent", "already_sent", "sent", "already_sent",
        "already_sent",
    ]
    subjects = [s for _, s, _ in call.sender().sent]
    assert len(subjects) == 4
    assert "30 days" in subjects[0] and "7 days" in subjects[1] and "2 days" in subjects[2]
    assert "overdue" in subjects[3]


@needs_postgres
def test_a_rotation_starts_the_stages_again_for_the_new_due_date(call, stack):
    _addresses(stack, A1)
    _days_left(2)
    assert call().json()["key_reminder"] == "sent"
    hks.record_rotation(
        DatabaseSession.get_engine(), today=TODAY, key_version=2, rows_changed=3
    )
    assert call().json()["key_reminder"] == "not_due"  # a year away
    _days_left(2)
    assert call().json()["key_reminder"] == "sent"  # the new due date gets its own reminder
    assert len(call.sender().sent) == 2


@needs_postgres
def test_without_a_mail_password_nothing_is_sent_and_the_stage_stays_open(call, stack):
    call.app.state.key_reminder_sender = None  # and no FINHIVE_SMTP_PASSWORD in the environment
    _addresses(stack, A1)
    _days_left(7)
    got = call()
    assert got.status_code == 200
    assert got.json() == {"purged": 0, "key_reminder": "no_password"}
    assert _sent_stages() == ()  # the banner shows; the reminder goes once a password is set


@needs_postgres
def test_with_a_password_in_the_environment_the_gmail_sender_is_used(
    call, stack, monkeypatch, caplog
):
    sent = []

    class Smtp:
        def __init__(self, host, port, timeout=None):
            sent.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, context=None):
            sent.append(("starttls",))

        def login(self, user, password):
            sent.append(("login", user, password))

        def send_message(self, message):
            sent.append(("send", message["To"], message["From"]))

    monkeypatch.setattr(key_reminders.smtplib, "SMTP", Smtp)
    monkeypatch.setenv(config.SMTP_FROM_ENV, "finhive.sender@gmail.com")
    monkeypatch.setenv(config.SMTP_PASSWORD_ENV, "app-password-value")
    call.app.state.key_reminder_sender = None  # the route builds the Gmail sender itself
    _addresses(stack, A1)
    _days_left(2)
    with caplog.at_level(logging.DEBUG):
        assert call().json()["key_reminder"] == "sent"
    assert sent == [
        ("connect", "smtp.gmail.com", 587),
        ("starttls",),
        ("login", "finhive.sender@gmail.com", "app-password-value"),
        ("send", A1, "finhive.sender@gmail.com"),
    ]
    assert "app-password-value" not in caplog.text and A1 not in caplog.text


@needs_postgres
def test_nothing_is_sent_without_addresses(call, stack):
    _days_left(2)
    assert call().json()["key_reminder"] == "no_addresses"
    assert call.sender().sent == []


@needs_postgres
def test_a_failed_send_is_logged_as_a_code_and_does_not_fail_the_call(call, stack, caplog):
    call.app.state.key_reminder_sender = FakeSender(fail=ConnectionRefusedError(A1))
    _addresses(stack, A1)
    _days_left(7)
    with caplog.at_level(logging.DEBUG):
        got = call()
    assert got.status_code == 200 and got.json()["key_reminder"] == "failed"
    assert "key reminder not sent (due_7, connect)" in caplog.text
    assert A1 not in caplog.text and "Refused" not in caplog.text
    assert _sent_stages() == ()  # given back
    call.app.state.key_reminder_sender = FakeSender()
    assert call().json()["key_reminder"] == "sent"  # the next call tries again


@needs_postgres
def test_an_unsigned_or_wrong_caller_triggers_nothing(call, stack):
    _addresses(stack, A1)
    _days_left(7)
    assert call(token=None).status_code == 401

    def refuse(token, audience):
        raise jwt.InvalidTokenError("bad")

    assert call(verifier=refuse).status_code == 401
    assert call(
        verifier=lambda t, a: {"email": "someone@else.example", "email_verified": True}
    ).status_code == 403
    assert call.sender().sent == [] and _sent_stages() == ()


def test_a_hosted_ledger_with_no_key_table_answers_no_state_and_still_purges(hosted, stack):
    """The hosted demo's SQLite ledger: no table, no row, no mail: the purge works as before."""
    stack.container.get_key_ring()
    client = stack.client()
    client.app.state.oidc_verifier = lambda t, a: {"email": CALLER, "email_verified": True}
    client.app.state.key_reminder_sender = FakeSender()
    got = client.post(PATH, headers={"Authorization": "Bearer t"})
    assert got.status_code == 200
    assert got.json()["purged"] == 0 and got.json()["key_reminder"] in {"no_state", "no_password"}
    assert client.app.state.key_reminder_sender.sent == []
