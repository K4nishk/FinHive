"""Upgrade the ledger: `python -m loan_manager.tools.upgrade_ledger` (STACK-FIX 6).

On a SQLite ledger it does what start-up does: a file copy to `backups/`, then the upgrade. On a
server database (`FINHIVE_DATABASE_URL`, Supabase) there is no file to copy, so the owner's backup
is the only way back from a migration that goes wrong (H-Q32, Q193). The command refuses to touch a
server database until the owner says, with `--backup-confirmed`, that the A6 backup job has just
run and is green. It checks that BEFORE it opens the database, so a refusal changes nothing.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from loan_manager import config

BACKUP_NOT_CONFIRMED = (
    "Refusing to upgrade a server database without a fresh backup. Run the A6 backup job "
    "(the backup workflow in the private finhive-ops repository) by hand, check that it is green, "
    "then run this command again with --backup-confirmed. Nothing was opened or changed."
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m loan_manager.tools.upgrade_ledger",
        description="Bring the ledger to the latest schema.",
    )
    parser.add_argument(
        "--backup-confirmed",
        action="store_true",
        help=(
            "A server database only: the A6 backup job has just run and is green. This is your "
            "word: nothing checks that a backup ran. "
            "A SQLite ledger is copied to backups/ first and needs no flag."
        ),
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))

    from loan_manager.infrastructure.database.database_url import (
        DatabaseUrlError,
        is_sqlite,
        resolve_database_url,
    )

    try:
        server = not is_sqlite(resolve_database_url(sqlite_path=config.DB_PATH))
    except DatabaseUrlError as exc:
        print(f"Cannot upgrade: {exc}.", file=sys.stderr)
        return 1
    if server and not args.backup_confirmed:
        print(BACKUP_NOT_CONFIRMED, file=sys.stderr)
        return 1

    from loan_manager.api.lifecycle import LEDGER_NOT_OPENED_STEP
    from loan_manager.container import Container
    from loan_manager.infrastructure.database.schema import LedgerInPublicSchemaError
    from loan_manager.infrastructure.database.session import DatabaseSession

    try:
        DatabaseSession.initialize()
    except LedgerInPublicSchemaError as exc:  # C2 review S4: fixed sentence, table names only
        print(f"Cannot upgrade: {exc}.", file=sys.stderr)
        return 1
    except Exception:  # noqa: BLE001 - the driver's text names the host and the user
        print(f"Cannot upgrade: {LEDGER_NOT_OPENED_STEP}.", file=sys.stderr)
        return 1
    try:
        Container().upgrade_ledger()
    except Exception as exc:  # noqa: BLE001 - the type only: the text can carry a path
        failed = f"The upgrade failed ({type(exc).__name__}). Check the ledger before going on."
        print(failed, file=sys.stderr)
        return 1
    finally:
        engine = DatabaseSession.get_engine()
        if engine is not None:
            engine.dispose()
    print("at head")
    return 0


if __name__ == "__main__":
    sys.exit(main())
