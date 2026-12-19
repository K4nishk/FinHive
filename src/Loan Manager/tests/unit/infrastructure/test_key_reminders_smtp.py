"""Lane KEYDUE item 4 (Q199): the Gmail SMTP sender, with `smtplib.SMTP` faked.

Nothing here opens a socket or sends mail: the fake records what it was asked, and the settings
come from a plain dict. The password comes only from the environment and never reaches a log
line.
"""

from __future__ import annotations

import logging
import smtplib
from datetime import date

import pytest
from loan_manager import config
from loan_manager.infrastructure.security import key_reminders

PASSWORD = "abcd efgh ijkl mnop"  # noqa: S105 - a made-up app password in a test
SENDER = "finhive.sender@gmail.com"
HOSTED = {config.HOSTED_ENV: "1", config.SMTP_FROM_ENV: SENDER, config.SMTP_PASSWORD_ENV: PASSWORD}


class FakeSMTP:
    """Records the conversation. `fail_login` and `refuse` make it misbehave the way Gmail can."""

    instances: list[FakeSMTP] = []
    fail_login: Exception | None = None
    refuse: set[str] = set()

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.steps: list[str] = []
        self.messages = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.steps.append("quit")
        return False

    def starttls(self, context=None):
        assert context is not None  # the default context: certificates are checked
        self.steps.append("starttls")

    def login(self, user, password):
        self.steps.append("login")
        self.credentials = (user, password)
        if FakeSMTP.fail_login is not None:
            raise FakeSMTP.fail_login

    def send_message(self, message):
        self.steps.append("send")
        if message["To"] in FakeSMTP.refuse:
            raise smtplib.SMTPRecipientsRefused({message["To"]: (550, b"no")})
        self.messages.append(message)


@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.fail_login = None
    FakeSMTP.refuse = set()
    monkeypatch.setattr(key_reminders.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


# ---- the settings -----------------------------------------------------------------------------


def test_the_sender_needs_hosted_mode_a_from_address_and_a_password() -> None:
    assert config.smtp_settings(HOSTED) == (SENDER, PASSWORD)
    assert config.smtp_settings({**HOSTED, config.SMTP_PASSWORD_ENV: ""}) is None
    assert config.smtp_settings({**HOSTED, config.SMTP_PASSWORD_ENV: "   "}) is None
    assert config.smtp_settings({**HOSTED, config.SMTP_FROM_ENV: ""}) is None
    assert config.smtp_settings({k: v for k, v in HOSTED.items() if k != config.HOSTED_ENV}) is None
    assert config.smtp_settings({}) is None


def test_no_password_means_no_sender() -> None:
    assert key_reminders.sender_from_environment({**HOSTED, config.SMTP_PASSWORD_ENV: ""}) is None
    assert key_reminders.sender_from_environment(HOSTED) is not None


def test_gmail_is_smtp_gmail_com_on_587() -> None:
    assert (config.SMTP_HOST, config.SMTP_PORT) == ("smtp.gmail.com", 587)


# ---- the conversation -------------------------------------------------------------------------


def test_it_starts_tls_before_it_logs_in_and_sends_one_message_per_address(fake_smtp) -> None:
    sender = key_reminders.sender_from_environment(HOSTED)
    accepted = sender.send(("a@example.org", "b@example.org"), "Subject", "Body text")
    assert accepted == 2
    (smtp,) = fake_smtp.instances
    assert (smtp.host, smtp.port) == ("smtp.gmail.com", 587)
    assert smtp.timeout == key_reminders.SMTP_TIMEOUT_SECONDS
    assert smtp.steps == ["starttls", "login", "send", "send", "quit"]
    assert smtp.credentials == (SENDER, PASSWORD)
    assert [m["To"] for m in smtp.messages] == ["a@example.org", "b@example.org"]
    assert all(m["From"] == SENDER and m["Subject"] == "Subject" for m in smtp.messages)
    assert "b@example.org" not in str(smtp.messages[0])  # no address sees another


def test_an_address_the_server_refuses_does_not_stop_the_others(fake_smtp) -> None:
    fake_smtp.refuse = {"a@example.org"}
    sender = key_reminders.sender_from_environment(HOSTED)
    assert sender.send(("a@example.org", "b@example.org"), "S", "B") == 1
    assert [m["To"] for m in fake_smtp.instances[0].messages] == ["b@example.org"]


def test_a_refused_login_raises_so_the_stage_is_given_back(fake_smtp) -> None:
    fake_smtp.fail_login = smtplib.SMTPAuthenticationError(535, b"bad credentials")
    sender = key_reminders.sender_from_environment(HOSTED)
    with pytest.raises(smtplib.SMTPAuthenticationError):
        sender.send(("a@example.org",), "S", "B")
    assert "send" not in fake_smtp.instances[0].steps


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (smtplib.SMTPAuthenticationError(535, b"x"), "auth"),
        (smtplib.SMTPServerDisconnected("x"), "connect"),
        (ConnectionRefusedError("x"), "connect"),
        (TimeoutError("x"), "connect"),
        (RuntimeError("x"), "send"),
    ],
)
def test_a_failure_is_named_by_a_fixed_code(failure, code) -> None:
    assert key_reminders._failure_code(failure) == code


def test_the_password_and_the_address_never_reach_a_log_line(fake_smtp, tmp_path, caplog) -> None:
    from loan_manager.infrastructure.database.models import HostedBase
    from loan_manager.infrastructure.database.session import create_sqlite_engine
    from loan_manager.infrastructure.security import hosted_key_state as hks

    engine = create_sqlite_engine(tmp_path / "ledger.db")
    HostedBase.metadata.create_all(engine)
    try:
        rotated = date(2026, 1, 1)
        hks.ensure(engine, today=rotated, key_version=1)
        hks.set_addresses(engine, ["owner@example.org"], today=rotated)
        fake_smtp.fail_login = smtplib.SMTPAuthenticationError(535, PASSWORD.encode())
        sender = key_reminders.sender_from_environment(HOSTED)
        with caplog.at_level(logging.DEBUG):
            outcome = key_reminders.send_due(engine, today=date(2026, 12, 25), sender=sender)
        assert outcome == "failed"
        assert PASSWORD not in caplog.text and "abcd" not in caplog.text
        assert "owner@example.org" not in caplog.text and SENDER not in caplog.text
        assert "(due_7, auth)" in caplog.text  # the stage and the code, nothing else
    finally:
        engine.dispose()


# ---- C3 N9: a slow Gmail cannot make the daily purge call run long ------------------------------


class Clock:
    """A clock the test moves: `time.monotonic` of `key_reminders`, and nothing else."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def slow(monkeypatch):
    """SMTP steps that each take 8 s of fake time, a socket that records its time-outs."""
    from types import SimpleNamespace

    clock = Clock()
    monkeypatch.setattr(key_reminders, "time", SimpleNamespace(monotonic=clock.monotonic))
    timeouts: list[float] = []

    class Sock:
        def settimeout(self, value):
            timeouts.append(value)

    class SlowSMTP(FakeSMTP):
        step_seconds = 8.0
        fail_on_send: int | None = None

        def __init__(self, host, port, timeout=None):
            super().__init__(host, port, timeout)
            self.sock = Sock()

        def starttls(self, context=None):
            clock.now += self.step_seconds
            super().starttls(context)

        def login(self, user, password):
            clock.now += self.step_seconds
            super().login(user, password)

        def send_message(self, message):
            clock.now += self.step_seconds
            if self.fail_on_send is not None and len(self.messages) + 1 == self.fail_on_send:
                raise TimeoutError("timed out")
            super().send_message(message)

    monkeypatch.setattr(key_reminders.smtplib, "SMTP", SlowSMTP)
    return SimpleNamespace(clock=clock, timeouts=timeouts, smtp=SlowSMTP)


def test_the_budget_and_the_step_limit_are_small_enough_for_a_scheduler_call() -> None:
    assert key_reminders.SMTP_TIMEOUT_SECONDS <= 5
    assert key_reminders.SEND_BUDGET_SECONDS <= 30


def test_no_message_starts_after_the_budget_and_the_rest_are_not_reached(slow, fake_smtp) -> None:
    sender = key_reminders.sender_from_environment(HOSTED)
    started = slow.clock.now
    five = tuple(f"p{n}@example.org" for n in range(5))
    accepted = sender.send(five, "S", "B")
    # 8 s TLS, 8 s login (16), the first message ends at 24: the budget (20 s) is gone
    assert accepted == 1
    assert slow.clock.now - started <= key_reminders.SEND_BUDGET_SECONDS + slow.smtp.step_seconds
    assert len(fake_smtp.instances[0].messages) == 1


def test_every_step_is_capped_by_what_is_left_of_the_budget(slow, fake_smtp) -> None:
    sender = key_reminders.sender_from_environment(HOSTED)
    sender.send(("a@example.org",), "S", "B")
    assert slow.timeouts and all(t <= key_reminders.SMTP_TIMEOUT_SECONDS for t in slow.timeouts)
    assert slow.timeouts[-1] < slow.timeouts[0]  # the last step had less than the first


def test_a_login_that_eats_the_budget_sends_nothing_and_counts_as_failed(slow, fake_smtp) -> None:
    slow.smtp.step_seconds = 12.0  # TLS 12, login 24: past the budget before the first message
    sender = key_reminders.sender_from_environment(HOSTED)
    assert sender.send(("a@example.org",), "S", "B") == 0  # `send_due` gives the stage back on 0
    assert fake_smtp.instances[0].messages == []
    slow.smtp.step_seconds = 21.0  # TLS alone is past it: the login never starts
    with pytest.raises(TimeoutError):
        sender.send(("a@example.org",), "S", "B")


def test_a_timeout_after_some_were_sent_returns_those_and_does_not_raise(slow, fake_smtp) -> None:
    slow.smtp.step_seconds = 1.0
    slow.smtp.fail_on_send = 2
    sender = key_reminders.sender_from_environment(HOSTED)
    three = ("a@example.org", "b@example.org", "c@example.org")
    assert sender.send(three, "S", "B") == 1  # raising would make the next call send "a" again
    assert [m["To"] for m in fake_smtp.instances[0].messages] == ["a@example.org"]


def test_a_timeout_before_any_was_sent_raises_so_the_stage_is_given_back(slow, fake_smtp) -> None:
    slow.smtp.step_seconds = 1.0
    slow.smtp.fail_on_send = 1
    sender = key_reminders.sender_from_environment(HOSTED)
    with pytest.raises(TimeoutError):
        sender.send(("a@example.org",), "S", "B")
