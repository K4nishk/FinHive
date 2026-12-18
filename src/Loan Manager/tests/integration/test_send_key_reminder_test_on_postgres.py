"""`send_key_reminder_test` against a Postgres ledger (lane KEYDUE item 5, Q199).

A throwaway database per test, skipped when `FINHIVE_TEST_POSTGRES_URL` is unset. The mail sender is
a fake: nothing leaves. The command must change nothing in the ledger.
"""

from __future__ import annotations

import base64
import smtplib
from collections.abc import Iterator
from datetime import date

import pytest
from loan_manager import config
from loan_manager.infrastructure.alembic_migrations import upgrade_to_head
from loan_manager.infrastructure.database import database_url
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.schema import ensure_schema
from loan_manager.infrastructure.database.session import ALEMBIC_ONLY_TABLES
from loan_manager.infrastructure.security import hosted_key_state as hks
from loan_manager.infrastructure.security.key_provider import set_active_key_ring
from loan_manager.tools import send_key_reminder_test as tool
from sqlalchemy.engine import Engine

from finhive.db.keys import KeyRing
from tests import postgres_support as pg

MASTER = b"\x62" * 32
KEY = base64.b64encode(MASTER).decode()
RING = KeyRing(current_version=1, masters={1: MASTER})
A1, A2 = "owner@example.org", "client.finance@example.org"
PASSWORD = "abcd efgh ijkl mnop"  # noqa: S105 - made up


class Fake:
    def __init__(self, fail: Exception | None = None, accepted: int | None = None) -> None:
        self.sent: list[tuple[tuple[str, ...], str, str]] = []
        self.fail, self.accepted = fail, accepted

    def send(self, recipients, subject, body) -> int:
        if self.fail is not None:
            raise self.fail
        self.sent.append((tuple(recipients), subject, body))
        return len(recipients) if self.accepted is None else self.accepted


@pytest.fixture
def ledger(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Engine, dict[str, str]]]:
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        env = {
            config.HOSTED_ENV: "1",
            config.DATABASE_URL_ENV: url.render_as_string(hide_password=False),
            config.SMTP_FROM_ENV: "finhive.sender@gmail.com",
            config.SMTP_PASSWORD_ENV: PASSWORD,
            "FINHIVE_KEY_VERSION": "1",
            "FINHIVE_MASTER_KEY_V1": KEY,
        }
        engine = database_url.create_database_engine(url)
        ensure_schema(engine)
        Base.metadata.create_all(
            engine,
            tables=[t for t in Base.metadata.sorted_tables if t.name not in ALEMBIC_ONLY_TABLES],
        )
        upgrade_to_head(engine)
        set_active_key_ring(RING)
        hks.ensure(engine, today=date(2026, 1, 1), key_version=1)
        try:
            yield engine, env
        finally:
            engine.dispose()
            set_active_key_ring(None)


def test_it_sends_one_marked_test_message_to_every_address_and_changes_nothing(
    ledger, capsys
) -> None:
    engine, env = ledger
    hks.set_addresses(engine, [A1, A2], today=date(2026, 1, 1))
    set_active_key_ring(None)  # the job has no ring until the command loads its own
    before = hks.read(engine)
    fake = Fake()
    assert tool.main([], env=env, sender=fake) == 0
    out = capsys.readouterr()
    assert out.out.strip() == "test reminder sent to 2 of 2 addresses"
    assert out.err == ""
    ((recipients, subject, body),) = fake.sent
    assert recipients == (A1, A2)
    assert "TEST" in subject and "TEST" in body and "No action is needed" in body
    assert "01 Jan 2027" in body  # the due date from the ledger
    assert A1 not in out.out + body and A2 not in out.out + body
    assert hks.read(engine) == before  # no stage taken, no date moved


def test_without_addresses_it_says_so_and_sends_nothing(ledger, capsys) -> None:
    engine, env = ledger
    fake = Fake()
    assert tool.main([], env=env, sender=fake) == 1
    assert "no reminder addresses" in capsys.readouterr().err
    assert fake.sent == []


@pytest.mark.parametrize(
    ("failure", "words"),
    [
        (smtplib.SMTPAuthenticationError(535, b"x"), "refused the login"),
        (ConnectionRefusedError("x"), "could not be reached"),
        (RuntimeError("x"), "could not be delivered"),
    ],
)
def test_a_failure_gets_one_fixed_sentence_and_no_address_password_or_text(
    ledger, capsys, failure, words
) -> None:
    engine, env = ledger
    hks.set_addresses(engine, [A1], today=date(2026, 1, 1))
    failure.args = (f"{A1} {PASSWORD}",)
    assert tool.main([], env=env, sender=Fake(fail=failure)) == 1
    err = capsys.readouterr().err
    assert words in err
    assert A1 not in err and PASSWORD not in err and "finhive.sender" not in err


def test_a_send_that_reaches_nobody_is_a_failure(ledger, capsys) -> None:
    engine, env = ledger
    hks.set_addresses(engine, [A1], today=date(2026, 1, 1))
    assert tool.main([], env=env, sender=Fake(accepted=0)) == 1
    assert "could not be delivered" in capsys.readouterr().err


def test_the_real_gmail_sender_is_used_when_none_is_given(ledger, capsys, monkeypatch) -> None:
    from loan_manager.infrastructure.security import key_reminders

    engine, env = ledger
    hks.set_addresses(engine, [A1], today=date(2026, 1, 1))
    seen = []

    class Smtp:
        def __init__(self, host, port, timeout=None):
            seen.append((host, port))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, context=None):
            seen.append("starttls")

        def login(self, user, password):
            seen.append(("login", user))

        def send_message(self, message):
            seen.append(("to", message["To"]))

    monkeypatch.setattr(key_reminders.smtplib, "SMTP", Smtp)
    assert tool.main([], env=env) == 0
    assert seen == [
        ("smtp.gmail.com", 587), "starttls", ("login", "finhive.sender@gmail.com"), ("to", A1)
    ]
