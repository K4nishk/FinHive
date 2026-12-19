"""Rotate the master key of a server ledger: `python -m loan_manager.tools.rotate_server_key`
(lane KEYROT, H-Q31 / Q192).

The hosted service reads its keys from the environment and never makes one (STACK-FIX item 2), so
the desktop's "Rotate now" (a key FILE) cannot rotate it. The owner's order is: add a new Secret
Manager version (`FINHIVE_MASTER_KEY_V<n+1>`), deploy with BOTH keys mapped and
`FINHIVE_KEY_VERSION` naming the new one, run this command once (a Cloud Run job), then unmap the
old key. See `docs/security/key-rotation.md`, "A hosted ledger".

The command re-encrypts every encrypted value and recalculates every blind index under the new key
in ONE transaction, under the ledger's upgrade (advisory) lock, with `key_rotation.reencrypt`:
either every row moves or none does. It refuses, before it opens the database, a SQLite ledger
(Account settings does that one), a missing `--backup-confirmed` (the A6 backup job, as
`upgrade_ledger` asks), a ring without the old key, and a `FINHIVE_KEY_VERSION` that is not the
newest key. Running it again is safe: rows already under the new key are left alone.

It prints counts and key version numbers only. A key, a URL, a path or a ledger value never reaches
its output, and an exception's text never does either (the driver's text names the host and user).
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence

from loan_manager import config

SQLITE_REFUSED = (
    "This command rotates the key of a server database. This ledger is a SQLite file: open "
    "Account settings, Encryption key, and select Rotate now. Nothing was opened or changed."
)
BACKUP_NOT_CONFIRMED = (
    "Refusing to rotate the key of a server database without a fresh backup. Run the A6 backup job "
    "(the backup workflow in the private finhive-ops repository) by hand, check that it is green, "
    "then run this command again with --backup-confirmed. Nothing was opened or changed."
)
KEYS_NOT_USABLE = (
    "The keys in the environment are not usable. Set FINHIVE_KEY_VERSION to the new version and "
    "FINHIVE_MASTER_KEY_V<n> (base64 of 32 random bytes) for the old key and for the new one. "
    "Nothing was opened or changed."
)
OLD_KEY_MISSING = (
    "Only one master key is set. Map the old key beside the new one (FINHIVE_MASTER_KEY_V<n> for "
    "both versions): without it the rows still under the old key cannot be read. Nothing was "
    "opened or changed."
)
NEW_KEY_NOT_CURRENT = (
    "FINHIVE_KEY_VERSION does not name the newest key. Set it to the new version, so that the "
    "rows move to the new key and not back to the old one. Nothing was opened or changed."
)
NOT_OPENED = "Cannot rotate: the ledger database could not be opened. Nothing was changed."
BUSY = (
    "Cannot rotate: another process is bringing the ledger up to date. Try again in a minute. "
    "Nothing was changed."
)
DATE_NOT_RECORDED = (
    "The key's rotation date was not recorded: this ledger has no key-date table yet. Run the "
    "ledger upgrade (python -m loan_manager.tools.upgrade_ledger --backup-confirmed), then run "
    "this command again."
)
DATE_RECORD_FAILED = (
    "The rows were re-encrypted, but the rotation date could not be recorded (failed: {kind}). "
    "Run this command again: it changes no row and records the date."
)
UNREADABLE = (
    "Cannot rotate: a stored value could not be read with the keys in the environment. Check "
    "that the old key is the one the ledger was last encrypted with. Nothing was changed."
)


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m loan_manager.tools.rotate_server_key",
        description=(
            "Re-encrypt a server ledger under the new master key (FINHIVE_KEY_VERSION), with "
            "the old key and the new one both in the environment."
        ),
    )
    parser.add_argument(
        "--backup-confirmed",
        action="store_true",
        help="The A6 backup job has just run and is green (required: it is the only way back).",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))
    env = os.environ if env is None else env

    from loan_manager.infrastructure.database.database_url import (
        DatabaseUrlError,
        create_database_engine,
        is_sqlite,
        resolve_database_url,
    )

    try:
        url = resolve_database_url(env, sqlite_path=config.DB_PATH)
    except DatabaseUrlError as exc:  # a fixed sentence: it never quotes the setting
        print(f"Cannot rotate: {exc}.", file=sys.stderr)
        return 1
    if is_sqlite(url):
        print(SQLITE_REFUSED, file=sys.stderr)
        return 1
    if not args.backup_confirmed:
        print(BACKUP_NOT_CONFIRMED, file=sys.stderr)
        return 1

    from finhive.db.keys import ConfigError, load_key_ring

    try:
        ring = load_key_ring(env)
    except ConfigError:  # its text names a variable; a fixed sentence says it all
        print(KEYS_NOT_USABLE, file=sys.stderr)
        return 1
    if len(ring.masters) < 2:
        print(OLD_KEY_MISSING, file=sys.stderr)
        return 1
    if ring.current_version != max(ring.masters):
        print(NEW_KEY_NOT_CURRENT, file=sys.stderr)
        return 1

    from loan_manager.application.interfaces.clock import SystemClock
    from loan_manager.infrastructure.alembic_migrations import (
        LedgerUpgradeBusyError,
        ledger_upgrade_lock,
    )
    from loan_manager.infrastructure.security import hosted_key_state
    from loan_manager.infrastructure.security.key_rotation import (
        UnreadableValueError,
        reencrypt,
    )

    try:
        engine = create_database_engine(url)
    except Exception:  # noqa: BLE001 - the driver's text names the host and the user
        print(NOT_OPENED, file=sys.stderr)
        return 1
    due_line: str | None = None
    rows: int | None = None  # set once the re-encryption has COMMITTED (C3 N4)
    try:
        try:
            with ledger_upgrade_lock(engine):
                rows = reencrypt(engine, ring)
                print(f"{rows} rows re-encrypted under key version {ring.current_version}")
                try:
                    # Lane KEYDUE (Q199): the next rotation is due one year from today.
                    today = SystemClock().today()
                    if hosted_key_state.record_rotation(
                        engine, today=today, key_version=ring.current_version, rows_changed=rows
                    ):
                        due = hosted_key_state.due_on_for(today)
                        due_line = f"next rotation due {due:%Y-%m-%d}"
                    elif not hosted_key_state.is_available(engine):
                        print(DATE_NOT_RECORDED, file=sys.stderr)
                except Exception as exc:  # noqa: BLE001 - the type only; the rows have moved
                    print(DATE_RECORD_FAILED.format(kind=type(exc).__name__), file=sys.stderr)
                    return 1
        except LedgerUpgradeBusyError:
            print(BUSY, file=sys.stderr)
            return 1
        except UnreadableValueError:
            print(UNREADABLE, file=sys.stderr)
            return 1
        except Exception as exc:  # noqa: BLE001 - the type only: the text can carry the host
            if rows is not None:  # the lock's own release failed after the rows moved
                print(DATE_RECORD_FAILED.format(kind=type(exc).__name__), file=sys.stderr)
            else:
                failed = f"Cannot rotate: failed ({type(exc).__name__}). Nothing was changed."
                print(failed, file=sys.stderr)
            return 1
    finally:
        engine.dispose()
    if due_line is not None:
        print(due_line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
