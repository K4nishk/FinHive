"""Start-up checks and ledger upkeep that every FinHive entry point shares. No UI toolkit here.

The web service and the API used to take these from the desktop's `main.py` (Q208).
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import Any

from loan_manager.infrastructure.logging.logger import get_logger
from loan_manager.infrastructure.recovery.recovery_service import RecoveryService

logger = get_logger(__name__)


def _on_windows() -> bool:
    return sys.platform == "win32"


def recovery_commands(db_path: Path, app_dir: Path, windows: bool | None = None) -> tuple[str, str]:
    """The (backup, change-directory) commands the recovery text prints.

    Windows gets cmd.exe wording, everything else gets shell wording. `windows`
    is injectable so tests can check both on any machine.
    """
    if windows is None:
        windows = _on_windows()
    if windows:
        return (
            f'copy "{db_path}" "%USERPROFILE%\\Desktop\\loans-backup-before-encryption.db"',
            f'cd /d "{app_dir}"',
        )
    return (
        f'cp "{db_path}" ~/Desktop/loans-backup-before-encryption.db',
        f'cd "{app_dir}"',
    )


# `python -m loan_manager....` resolves from the app's own folder, with the launcher's Python.
_APP_DIR = Path(__file__).resolve().parent.parent
_PROPOSALS_MODULE = "loan_manager.infrastructure.migrations.add_report_proposal_columns"


def encryption_steps(db_path: Path, key_file: Path) -> str:
    """What to do with a ledger from before encryption at rest (ARB D-15). Shown, never run."""
    backup, cd = recovery_commands(db_path, _APP_DIR)
    return f"""
{db_path}
was created before encryption at rest became mandatory, so it still holds
unencrypted records. It must be encrypted once before FinHive will open it.
This is NOT done automatically: afterwards the data can only be read with your
master key, and that is your decision to make about your only copy.

STEP 1 - Take your own backup, somewhere outside the app folder.

    {backup}

  Keep it until you have checked your records. The migration also writes its
  own copy beside the ledger, but yours is the one that matters.

STEP 2 - Back up your master key, if you have not already.

  Unless you set FINHIVE_KEY_VERSION / FINHIVE_MASTER_KEY_V1 yourself, it is
      {key_file}
  Store a copy away from the ledger backup (a USB drive or password manager).
  Losing the key loses the data: there is no recovery path.

STEP 3 - Run the migration.

    {cd}
    "{sys.executable}" -m loan_manager.infrastructure.migrations.encrypt_existing_rows

  It encrypts every record in one transaction and checks each one before it
  commits. If any row fails the check, nothing is written.

STEP 4 - Start FinHive again and check your records"""  # the caller ends the sentence


def report_proposal_steps(db_path: Path) -> str:
    """What to do with a ledger from before report proposals (KCH-242). Shown, never run."""
    _, cd = recovery_commands(db_path, _APP_DIR)
    return f"""
{db_path}
was created before report proposals became part of the ledger, so it is missing
columns FinHive now needs. This is NOT done automatically: it rebuilds a table
in place on your only copy. A backup is written beside the ledger first.

Run these two commands:

    {cd}
    "{sys.executable}" -m {_PROPOSALS_MODULE} --db "{db_path}"

Then start FinHive again and check your records"""  # the caller ends the sentence


def warn_if_data_dir_overridden(env: dict[str, str] | None = None) -> bool:
    """FINHIVE_DATA_DIR points the app at another data folder. Set by mistake,
    the app opens an empty ledger and looks as if the data has gone, so say so
    in the log every time (ARB D-19 review, decision 5). Returns True if set."""
    import os

    from loan_manager.config import DATA_DIR

    value = (env if env is not None else os.environ).get("FINHIVE_DATA_DIR", "").strip()
    if value:
        logger.warning(
            "FINHIVE_DATA_DIR is set, so the app is using another data folder: %s", DATA_DIR
        )
    return bool(value)


def check_recovery_file() -> bool:
    """Is an approval-recovery file waiting? It means an approval was in progress when the app
    last closed. Warns (log and console) and returns True; False when there is none. A file that
    cannot be inspected raises, so a caller that must not serve (the API) stops."""
    if not RecoveryService().exists():
        return False
    logger.warning(
        "approval_recovery.tmp detected — an approval was in progress when the app last closed. "
        "Please check the Pending Approval queue and verify security records."
    )
    print(
        "\nWARNING: An approval was in progress when the application last closed. "
        "Please check the Pending Approval queue and verify security records.\n"
    )
    return True


def recompute_statuses(container: Any) -> int:
    """Recompute every security's status from its dates, overriding the stored one (CLAUDE.md: it
    runs on every launch). Returns how many securities changed."""
    from loan_manager.application.use_cases.securities.recompute_statuses import (
        RecomputeAllStatuses,
    )

    updated = RecomputeAllStatuses(container.get_uow, clock=container.clock).execute()
    logger.info(f"Recomputed statuses for {updated} securities")
    return updated


class DailyStatusRecompute:
    """Statuses follow the dates, and a service can run for days. Call `run()` often (the hourly
    job does): it recomputes when the date has changed since its last successful run."""

    def __init__(self, container: Any) -> None:
        self._container = container
        self._done_for: date | None = None

    def run(self) -> None:
        """Never raises: a run that fails logs the error TYPE only and the next call retries."""
        try:
            today = self._container.clock.today()
            if today == self._done_for:
                return
            recompute_statuses(self._container)
        except Exception as exc:  # noqa: BLE001 - the service keeps serving
            logger.warning("status recompute failed (%s)", type(exc).__name__)
            return
        self._done_for = today
