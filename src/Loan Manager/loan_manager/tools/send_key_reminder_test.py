"""Send one TEST reminder email: `python -m loan_manager.tools.send_key_reminder_test`
(lane KEYDUE, Q199).

The daily reminder only goes at 30, 7 and 2 days before the key is due and when it is
overdue, so a wrong Gmail app password would stay hidden for months. This command sends one
clearly marked TEST message to the owner's reminder addresses now, with the same sender and
the same environment as the service (the hosted setting, `FINHIVE_DATABASE_URL`, the master
key, `FINHIVE_SMTP_FROM`, `FINHIVE_SMTP_PASSWORD`), so the owner finds out today. It changes
nothing in the ledger: no stage is taken, no date moves.

It refuses, before it opens the database, a service that is not hosted, a SQLite ledger and a
missing mail password. It prints counts and one fixed sentence per failure: never an address,
the password, a URL or an exception's text.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence

from loan_manager import config

NOT_HOSTED = (
    "This command is for the hosted service: run it with the service's own environment (the "
    "hosted setting included). Nothing was opened or sent."
)
SQLITE_LEDGER = (
    "The reminder addresses live in a server database. This ledger is a SQLite file. Nothing was "
    "opened or sent."
)
NO_MAIL_SETUP = (
    "No mail is set up: FINHIVE_SMTP_FROM and FINHIVE_SMTP_PASSWORD (the Gmail app password, from "
    "Secret Manager) must both be set. Nothing was opened or sent."
)
KEYS_NOT_USABLE = (
    "The master key in the environment is not usable (FINHIVE_KEY_VERSION and "
    "FINHIVE_MASTER_KEY_V<n>): the addresses are encrypted with it. Nothing was sent."
)
NOT_OPENED = "Cannot send: the ledger database could not be opened. Nothing was sent."
NO_TABLE = "Cannot send: this ledger has no key-date table yet. Run the ledger upgrade first."
NO_ADDRESSES = (
    "There are no reminder addresses yet. Add one under Account settings, Encryption key, "
    "Reminder emails. Nothing was sent."
)
NOT_SENT = {
    "auth": "Not sent: Gmail refused the login. Check FINHIVE_SMTP_FROM and the app password.",
    "connect": "Not sent: smtp.gmail.com:587 could not be reached.",
    "send": "Not sent: the mail could not be delivered to any address.",
}


def main(
    argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None, sender=None
) -> int:
    """`sender` lets a test pass a fake; None builds the Gmail sender from `env`."""
    if argv:
        print("This command takes no arguments.", file=sys.stderr)
        return 2
    env = os.environ if env is None else env
    if not config.hosted_mode(env):
        print(NOT_HOSTED, file=sys.stderr)
        return 1

    from loan_manager.infrastructure.database.database_url import (
        DatabaseUrlError,
        create_database_engine,
        is_sqlite,
        resolve_database_url,
    )

    try:
        url = resolve_database_url(env, sqlite_path=config.DB_PATH)
    except DatabaseUrlError as exc:  # a fixed sentence: it never quotes the setting
        print(f"Cannot send: {exc}.", file=sys.stderr)
        return 1
    if is_sqlite(url):
        print(SQLITE_LEDGER, file=sys.stderr)
        return 1
    from loan_manager.infrastructure.security import hosted_key_state, key_reminders

    if sender is None:
        sender = key_reminders.sender_from_environment(env)
    if sender is None:
        print(NO_MAIL_SETUP, file=sys.stderr)
        return 1

    from finhive.db.keys import ConfigError, load_key_ring
    from loan_manager.application.interfaces.clock import SystemClock
    from loan_manager.infrastructure.security.key_provider import set_active_key_ring

    try:
        set_active_key_ring(load_key_ring(env))  # the addresses are encrypted with it
    except ConfigError:  # its text names a variable
        print(KEYS_NOT_USABLE, file=sys.stderr)
        return 1
    try:
        engine = create_database_engine(url)
    except Exception:  # noqa: BLE001 - the driver's text names the host and the user
        print(NOT_OPENED, file=sys.stderr)
        return 1
    try:
        try:
            if not hosted_key_state.is_available(engine):
                print(NO_TABLE, file=sys.stderr)
                return 1
            recipients = hosted_key_state.confirmed_addresses(engine)
            state = hosted_key_state.read(engine)
        except Exception as exc:  # noqa: BLE001 - the type only: the text can carry the host
            failed = f"Cannot send: the ledger could not be read ({type(exc).__name__})."
            print(failed, file=sys.stderr)
            return 1
    finally:
        engine.dispose()
    if not recipients:
        print(NO_ADDRESSES, file=sys.stderr)
        return 1

    today = SystemClock().today()
    if state is None:
        when = "The ledger has no key date yet (the service writes it at its first start)."
    else:
        left = hosted_key_state.days_left(state.due_on, today)
        when = f"The key is due for rotation on {state.due_on:%d %b %Y} ({left} days left)."
    subject = "FinHive: TEST of the key rotation reminder"
    body = (
        "This is a TEST message from FinHive. No action is needed.\n\n"
        f"{when}\n\n"
        "If you can read this, the real reminders (30, 7 and 2 days before the due date, and when "
        "it is overdue) will reach this address.\n"
    )
    try:
        accepted = sender.send(recipients, subject, body)
    except Exception as exc:  # noqa: BLE001 - a fixed sentence per code; never the text
        print(NOT_SENT[key_reminders._failure_code(exc)], file=sys.stderr)
        return 1
    if accepted < 1:
        print(NOT_SENT["send"], file=sys.stderr)
        return 1
    print(f"test reminder sent to {accepted} of {len(recipients)} addresses")
    return 0


if __name__ == "__main__":
    sys.exit(main())
