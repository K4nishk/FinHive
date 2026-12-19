"""The hosted key's rotation reminders by email (lane KEYDUE, Q199).

`send_due` is what the daily Cloud Scheduler call runs (through `Container.send_key_reminder`):
it looks at the hosted key's due date and sends at most ONE reminder, for the stage the key is in
(`due_30`, `due_7`, `due_2`, `overdue`), once per stage per due date. The stage is taken in the
database before anything is sent (`hosted_key_state.claim_stage`), so a retry, a second call or
two calls at once never send twice; a send that fails gives the stage back and the next call
tries again.

The mail goes by Gmail SMTP (`smtp.gmail.com:587`, STARTTLS) from `FINHIVE_SMTP_FROM` with the
app password `FINHIVE_SMTP_PASSWORD` (Secret Manager). No password, no email: `send_due` answers
`no_password`, claims nothing, and the web banner still shows. The text is plain: the due date,
the days left and the runbook's name. No ledger data. One message per address, so no address sees
another.

Log lines carry fixed words only: an outcome word, a stage name and a failure code. Never an
address, the password or an exception's text (rule 9).
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import time
from collections.abc import Mapping, Sequence
from datetime import date
from email.message import EmailMessage
from typing import Protocol

from sqlalchemy.engine import Engine

from loan_manager import config
from loan_manager.infrastructure.security import hosted_key_state

logger = logging.getLogger(__name__)

RUNBOOK = 'docs/security/key-rotation.md, section "A hosted ledger"'
# C3 N9: the reminder goes out inside the daily purge call, whose caller (Cloud Scheduler) gives up
# after a while. One send is bounded twice: no single network step waits longer than
# `SMTP_TIMEOUT_SECONDS`, and the whole conversation (connect, TLS, login, every message) has
# `SEND_BUDGET_SECONDS` in total. Once the budget is used up no new step starts, so a slow Gmail
# costs the purge at most about the budget (20 s), whatever the number of addresses. A send that
# ran out before it began makes `send_due` give the stage back, and the next daily call tries again;
# addresses not reached when the budget ran out are the ones that get no mail for that stage.
SMTP_TIMEOUT_SECONDS = 5
SEND_BUDGET_SECONDS = 20


class MailSender(Protocol):
    def send(self, recipients: Sequence[str], subject: str, body: str) -> int:
        """Send one message to each address; return how many were accepted. Raise when nothing
        could be sent at all (no connection, a refused login)."""


class SmtpSender:
    """Gmail SMTP with STARTTLS. Tests replace it with a fake: nothing here runs in them but its
    own unit test, with `smtplib.SMTP` faked."""

    def __init__(self, sender: str, password: str) -> None:
        self._sender = sender
        self._password = password

    def send(self, recipients: Sequence[str], subject: str, body: str) -> int:
        accepted = 0
        host, port = config.SMTP_HOST, config.SMTP_PORT
        deadline = time.monotonic() + SEND_BUDGET_SECONDS
        with smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT_SECONDS) as server:

            def arm() -> None:
                """Start no step after the budget; cap the step to what is left of it."""
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("the send's time is used up")
                sock = getattr(server, "sock", None)
                if sock is not None:
                    sock.settimeout(min(SMTP_TIMEOUT_SECONDS, left))

            arm()
            server.starttls(context=ssl.create_default_context())
            arm()
            server.login(self._sender, self._password)
            for address in recipients:
                if deadline - time.monotonic() <= 0:
                    break  # the rest are not reached: `accepted` says how many were
                arm()
                message = EmailMessage()
                message["From"] = self._sender
                message["To"] = address
                message["Subject"] = subject
                message.set_content(body)
                try:
                    server.send_message(message)
                except smtplib.SMTPException:
                    continue  # this address only; the others still go
                except OSError:  # a step timed out or the line dropped
                    if accepted:
                        break  # those already sent stay sent: raising would send them again
                    raise
                accepted += 1
        return accepted


def sender_from_environment(env: Mapping[str, str] | None = None) -> MailSender | None:
    """The Gmail sender, or None when the address or the app password is not set."""
    settings = config.smtp_settings(env)
    return None if settings is None else SmtpSender(*settings)


def subject_and_body(stage: str, due_on: date, left: int) -> tuple[str, str]:
    """The reminder's words. Plain text; the date, the days left and the runbook's name only."""
    if stage == "overdue":
        late = -left
        days = f"{late} day{'' if late == 1 else 's'}"
        subject = "FinHive: the hosted encryption key rotation is overdue"
        headline = (
            "The yearly rotation of the hosted FinHive encryption key was due on "
            f"{due_on:%d %b %Y}. It is {days} overdue."
        )
    else:
        days = f"{left} day{'' if left == 1 else 's'}" if left > 0 else "today"
        due_phrase = f"in {days}" if left > 0 else days
        subject = f"FinHive: the hosted encryption key rotation is due {due_phrase}"
        headline = (
            f"The yearly rotation of the hosted FinHive encryption key is due {due_phrase}, "
            f"on {due_on:%d %b %Y}."
        )
    body = (
        f"{headline}\n\n"
        f"How to rotate it: {RUNBOOK}.\n\n"
        "This is an automatic reminder from FinHive. You get one at 30 days, 7 days and 2 days "
        "before the due date, and one when it is overdue. The list of addresses is under "
        "Account settings in FinHive.\n"
    )
    return subject, body


def confirmation_subject_and_body(code: str) -> tuple[str, str]:
    """The one email a new address gets (Q203): a code, who it is for, how long it works. Plain
    text; no ledger data, no link (a link in a mail is what a phishing mail looks like)."""
    hours = hosted_key_state.CONFIRM_VALID_HOURS
    subject = "FinHive: confirm this address for key rotation reminders"
    body = (
        "Someone set up FinHive to send the yearly encryption key rotation reminders to this "
        "address.\n\n"
        f"If that is right, give this code to the FinHive owner, who types it under Account "
        f"settings, Reminder emails:\n\n    {code}\n\n"
        f"It works once and stops working {hours} hours after this email was sent. Until it is "
        "typed in, no reminder goes to this address.\n\n"
        "If you did not expect this, do nothing: you will not get any reminder.\n"
    )
    return subject, body


def send_confirmation(sender: MailSender | None, address: str, code: str) -> str:
    """Email one code. Returns `sent`, `not_configured` (no sender) or `failed`. Never raises,
    and logs a fixed word only: never the address, the code or an exception's text (rule 9)."""
    if sender is None:
        return "not_configured"
    subject, body = confirmation_subject_and_body(code)
    try:
        accepted = sender.send([address], subject, body)
    except Exception as exc:  # noqa: BLE001 - a fixed code; never the text
        logger.error("key reminder confirmation not sent (%s)", _failure_code(exc))
        return "failed"
    if accepted < 1:
        logger.error("key reminder confirmation not sent (send)")
        return "failed"
    logger.warning("key reminder confirmation sent")
    return "sent"


def _failure_code(exc: BaseException) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "auth"
    if isinstance(exc, (OSError, smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected)):
        return "connect"
    return "send"


def send_due(engine: Engine, *, today: date, sender: MailSender | None) -> str:
    """Send the reminder due today, if there is one. Returns one fixed word:

    `sent`, `not_due` (more than 30 days out), `already_sent`, `no_state` (no ledger row or not a
    server ledger), `no_addresses` (none, or none confirmed yet), `no_password` (no sender), or
    `failed`. Never raises."""
    try:
        state = hosted_key_state.read(engine)
        if state is None:
            return "no_state"
        stage = state.stage(today)
        if stage is None:
            return "not_due"
        if stage in state.sent_for_current_due_date():
            return "already_sent"
        recipients = hosted_key_state.confirmed_addresses(engine)  # Q203: confirmed ones only
        if not recipients:
            logger.warning("key reminder skipped: no confirmed addresses (%s)", stage)
            return "no_addresses"
        if sender is None:
            logger.warning("key reminder skipped: no mail password set (%s)", stage)
            return "no_password"
        claimed = hosted_key_state.claim_stage(engine, stage=stage, today=today)
        if claimed is None:
            return "already_sent"
        left = hosted_key_state.days_left(state.due_on, today)
        subject, body = subject_and_body(stage, state.due_on, left)
        try:
            accepted = sender.send(recipients, subject, body)
        except Exception as exc:  # noqa: BLE001 - a fixed code; never the text
            logger.error("key reminder not sent (%s, %s)", stage, _failure_code(exc))
            hosted_key_state.release_stage(engine, claimed=claimed, stage=stage)
            return "failed"
        if accepted < 1:
            logger.error("key reminder not sent (%s, send)", stage)
            hosted_key_state.release_stage(engine, claimed=claimed, stage=stage)
            return "failed"
        logger.warning("key reminder sent (%s, %d of %d)", stage, accepted, len(recipients))
        return "sent"
    except Exception as exc:  # noqa: BLE001 - the daily call must answer; the type only
        logger.error("key reminder check failed (%s)", type(exc).__name__)
        return "failed"
