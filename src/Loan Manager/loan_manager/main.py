"""
Application entry point.
Startup sequence:
1. Setup logging
2. Check for approval_recovery.tmp
3. Initialize database (create tables)
4. Launch UI (Stage 5)
5. Start the web API inside this process (Q84), unless `--no-api` is given

Options: `--no-api` leaves the web API off. `--api` is accepted and does nothing: the API is on by
default since wave 4, and the launchers' old `--api` (API instead of the desktop) is gone.
"""
import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.logging.logger import get_logger, setup_logging
from loan_manager.infrastructure.recovery.recovery_service import RecoveryService
from loan_manager.selfcheck import is_selfcheck_run

logger = get_logger(__name__)


def _on_windows() -> bool:
    return sys.platform == "win32"


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    """The command line of `python -m loan_manager.main`. Words it does not know (`demo`,
    `demo-reset`, `--smoke`, which the launchers handle) are ignored."""
    parser = argparse.ArgumentParser(prog="loan_manager.main", add_help=False, allow_abbrev=False)
    parser.add_argument("--no-api", action="store_true", dest="no_api")
    parser.add_argument("--api", action="store_true")  # a no-op: the API is on by default
    args, _ignored = parser.parse_known_args(list(argv))
    return args


# Owner-approved status-bar sentence (Q91) for any failure of the web API other than a port in use,
# which has its own (`embedded_api.port_in_use_message`). The cause goes to the log, type only.
API_FAILED_MESSAGE = "Web API not started. Details are in the log."

# Q160 (owner-accepted, desktop-visible): a second FinHive quits before it opens anything. One
# plain sentence, then what to do. Printed to the console the launcher keeps open (`pause`).
DESKTOP_ALREADY_OPEN = """
FinHive is already open.

What to do: use the FinHive that is open (its window, or FinHive Web in your browser).
To open this one instead, close the other first (for FinHive Web, close its window),
then start FinHive again.
"""


def start_web_api(container: Container, window, *, recovery_pending: bool = False):
    """Start the HTTP API inside this process (wave 4, Q84; decision Q9: 127.0.0.1 only) and
    return it, or None when it did not start. NOTHING here may stop the desktop: a missing
    uvicorn, an error in `loan_manager.api`, a port in use all leave the window open. A port in
    use gets one log line and one sentence in the status bar; any other failure gets one log
    line (the error type only) and the Q91 sentence."""
    message: str | None = None
    api = None
    try:
        from loan_manager.embedded_api import EmbeddedApi, port_in_use_message

        # A launcher self-check serves on any free port, never the real 8765.
        api = EmbeddedApi(
            container,
            port=0 if is_selfcheck_run() else None,
            recovery_pending=recovery_pending,
        )
        outcome = api.start()
        if outcome == "port_in_use":
            message = port_in_use_message(api.requested_port)
        elif outcome != "started":
            message = API_FAILED_MESSAGE
    except Exception as exc:  # noqa: BLE001 - the desktop opens without the API
        logger.warning("Web API not started: %s", type(exc).__name__)
        message = API_FAILED_MESSAGE
    if message is not None:
        try:
            from PySide6.QtWidgets import QLabel

            window.statusBar().addPermanentWidget(QLabel(message))
        except Exception as exc:  # noqa: BLE001 - no status line is no reason to stop
            logger.warning("Web API status not shown: %s", type(exc).__name__)
        return None
    logger.info("Web API listening on 127.0.0.1:%s", api.port)
    _show_web_address(window, api.port)
    return api


def web_address_message(port: int) -> str:
    """The one status-bar line a started web API adds (Q95, accepted by the owner)."""
    return f"Web app: http://127.0.0.1:{port}/"


def _show_web_address(window, port: int | None) -> None:
    """Show where the web app is. A failure here is no reason to stop the desktop."""
    if port is None:
        return
    try:
        from PySide6.QtWidgets import QLabel

        window.statusBar().addPermanentWidget(QLabel(web_address_message(port)))
    except Exception as exc:  # noqa: BLE001 - no status line is no reason to stop
        logger.warning("Web app address not shown: %s", type(exc).__name__)


def _selfcheck_api_answers(api) -> bool:
    """The self-check's proof that the in-process API serves: /api/admin/health gives 200."""
    import urllib.request

    try:
        if not api.wait_started(10):
            return False
        url = f"http://127.0.0.1:{api.port}/api/admin/health"
        with urllib.request.urlopen(url, timeout=10) as answer:  # noqa: S310 - loopback http
            return answer.status == 200
    except Exception as exc:  # noqa: BLE001 - reported by the caller
        logger.warning("self-check: the web API did not answer: %s", type(exc).__name__)
        return False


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


def _run_event_loop(app, api=None) -> int:
    """Run the Qt event loop. Under `loan_manager.selfcheck` (which sets
    FINHIVE_SELFCHECK and a throwaway FINHIVE_DATA_DIR) the loop quits itself
    shortly after the window shows, so a launcher smoke run can exit 0. If the web API
    started, the self-check first asks it for /api/admin/health and exits 1 when it does not
    answer; an API that did not start (`api` is None) never fails the self-check."""
    if is_selfcheck_run():
        from PySide6.QtCore import QTimer

        def finish() -> None:
            if api is not None and not _selfcheck_api_answers(api):
                print("SELFCHECK FAILED: the web API did not answer", file=sys.stderr)
                app.exit(1)
                return
            app.quit()

        QTimer.singleShot(500, finish)
    return app.exec()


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
    """Step 1: is an approval-recovery file waiting? It means an approval was in progress when
    the app last closed. Warns (log and console) and returns True; False when there is none.
    A file that cannot be inspected raises, so a caller that must not serve (the API) stops."""
    if not RecoveryService().exists():
        return False
    logger.warning(
        "approval_recovery.tmp detected — an approval was in progress when the app last closed. "
        "Please check the Pending Approval queue and verify loan records."
    )
    print(
        "\nWARNING: An approval was in progress when the application last closed. "
        "Please check the Pending Approval queue and verify loan records.\n"
    )
    return True


def recompute_statuses(container: Container) -> int:
    """Step 4: recompute every loan's status from its dates, overriding the stored one
    (CLAUDE.md: it runs on every launch). Returns how many loans changed."""
    from loan_manager.application.use_cases.loans.recompute_statuses import RecomputeAllStatuses

    updated = RecomputeAllStatuses(container.get_uow, clock=container.clock).execute()
    logger.info(f"Recomputed statuses for {updated} loans")
    return updated


def purge_expired_at_start(container: Container) -> int:
    """Step 4a (Q130): delete every report whose time ran out while the app was closed, before
    any tab reads the ledger, with or without the web API. Returns how many went. Never raises:
    a purge that fails logs the error TYPE only and the app starts; the next start (or the API's
    hourly purge) tries again."""
    from loan_manager.application.use_cases.reports.purge_expired_reports import (
        purge_expired_reports,
    )

    try:
        return len(purge_expired_reports(container.get_uow, container.clock))
    except Exception as exc:  # noqa: BLE001 - an expiry purge must never stop the app
        logger.warning("report expiry purge failed (%s)", type(exc).__name__)
        return 0


def refuse_ledger_busy() -> None:
    """#111: another copy of the app held the upgrade lock for the whole wait. Say so in words
    and stop. Used at the database step (review N1: `create_all` takes the lock) and at step 3d."""
    logger.error("Ledger upgrade is held by another process -- refusing to start")
    print(
        """
Cannot start Loan Manager.

Another Loan Manager window is still bringing the database up to date, and it did
not finish in time. Nothing was changed that you need to undo.

What to do: wait a minute, then start Loan Manager again. If it keeps happening,
close every Loan Manager window (check the task manager for a stuck one), then
start it once.
""",
        file=sys.stderr,
    )
    sys.exit(1)


def claim_instance_or_quit() -> None:
    """Step 0 (Q160): this process's slot, before the log, the key or the ledger is opened. A
    second FinHive prints the owner-accepted sentence and what to do, and exits 1 having
    changed nothing. A data folder whose slot cannot be made refuses too (error type only)."""
    from loan_manager.infrastructure import single_instance

    try:
        single_instance.claim_for_process()
    except single_instance.AlreadyOpenError:
        print(DESKTOP_ALREADY_OPEN, file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        print(
            "\nCannot start Loan Manager: its data folder could not be used "
            f"({type(exc).__name__}).\n",
            file=sys.stderr,
        )
        sys.exit(1)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    claim_instance_or_quit()
    from loan_manager.infrastructure import single_instance

    try:
        _run(args)
    finally:
        single_instance.release_for_process()


def _run(args: argparse.Namespace) -> None:
    setup_logging()
    logger.info("Loan Manager starting up")
    warn_if_data_dir_overridden()

    # Step 1: Check for crash recovery file
    recovery_pending = check_recovery_file()

    # Step 2: Initialize database
    from loan_manager.config import DB_PATH, LOG_FILE

    logger.info(f"Using database at {DB_PATH}")
    from loan_manager.infrastructure.alembic_migrations import LedgerUpgradeBusyError

    try:
        DatabaseSession.initialize()
    except LedgerUpgradeBusyError:  # review N1: create_all waits for another start-up's lock
        refuse_ledger_busy()
    logger.info("Database initialized")

    # Step 3: Wire container
    container = Container()
    logger.info("Container initialized")

    # Step 3a: Prove the master key is usable BEFORE anything can write.
    # ARB D-15 makes encryption at rest mandatory. Deferring this to the first
    # encrypting write is the failure mode key_provider exists to prevent: a
    # half-configured key encrypts some rows with a key that is gone on the next
    # launch, which is indistinguishable from data loss.
    from loan_manager.infrastructure.security.key_provider import (
        KeyConfigurationError,
    )

    try:
        container.get_key_ring()
    except KeyConfigurationError as exc:
        logger.error("Encryption key unusable — refusing to start")
        print(f"\nCannot start Loan Manager.\n\n{exc}\n", file=sys.stderr)
        sys.exit(1)
    logger.info("Encryption key ring loaded")

    # Step 3b: Refuse to run against a pre-encryption database.
    # create_all() above creates missing TABLES but never ALTERs an existing
    # one, so a database written before KCH-227 still holds plaintext and
    # lacks the _bidx/key_version columns. Without this check the next line
    # (RecomputeAllStatuses) dies with
    # "no such column: loans.borrower_name_bidx" before any UI exists -- a
    # traceback on a black screen, with the real cause three layers down.
    # The migration is NOT run automatically: encryption is one-way, and
    # doing it to someone's only copy of their loan book without them asking
    # is not a decision this code gets to make.
    from loan_manager.config import DB_PATH, KEY_FILE
    from loan_manager.infrastructure.migrations.encrypt_existing_rows import (
        needs_migration,
    )

    if needs_migration(DB_PATH):
        logger.error("Database predates encryption at rest — refusing to start")
        app_dir = Path(__file__).resolve().parent.parent
        backup_cmd, cd_cmd = recovery_commands(DB_PATH, app_dir)
        print(
            f"""
Cannot start Loan Manager.

{DB_PATH}
was created before encryption at rest became mandatory (ARB D-15), so it
still holds unencrypted records. It must be encrypted once before the app
will open it.

This is NOT done automatically. Encryption is one-way: afterwards the data
can only be read with the master key you have configured, and that is not a
decision this program should make silently about your only copy of the loan
book.


STEP 1 — Take your own backup, somewhere outside the app folder.

    {backup_cmd}

  Keep it until you have confirmed the app opens and your records look
  right. The migration also writes its own copy beside the database, as
  loans.db.pre-encryption-backup, but a backup on the same disk in the same
  folder is a convenience, not a backup. Yours is the one that matters.


STEP 2 — Back up your master key, if you have not already.

  Unless you set FINHIVE_KEY_VERSION / FINHIVE_MASTER_KEY_V1 yourself
  (e.g. in ops/.env.local), it is the file
      {KEY_FILE}
  which the app created on its first launch. Store a copy somewhere separate
  from the database backup -- a USB drive or password manager, not the same
  folder. After Step 3 the two are useless apart: losing the key loses the
  data, and there is no recovery path.


STEP 3 — Run the migration.

    {cd_cmd}
    python -m loan_manager.infrastructure.migrations.encrypt_existing_rows

  It encrypts every record in a single transaction, then decrypts each one
  back and compares it to the original value before committing. If any row
  does not survive that round trip, nothing is written at all. It finishes
  by compacting the file, which is what actually removes the old plaintext
  -- encrypting the rows alone leaves the previous values readable in the
  file's free space.


STEP 4 — Start Loan Manager again.

  It will open normally. Check that your loans are present and correct,
  then you can delete the backups from Step 1.
""",
            file=sys.stderr,
        )
        sys.exit(1)

    # Step 3c: Refuse to run against a pre-KCH-242 database.
    # Mirrors Step 3b exactly, for the same reason: `create_all()` only
    # creates missing TABLES, so a database written before this issue lacks
    # `reports.actor`/`report_records.borrower_group_ct` and every other
    # column the CREATE-proposal flow (KCH-243+) needs. This migration
    # ALWAYS rebuilds `report_records` (nullable reference_id/giving_date
    # requires SQLite's 12-step rebuild, not a plain ALTER) on the
    # operator's real ledger, so it is refuse-and-instruct here too, never
    # auto-applied from startup -- same one-way-transform reasoning as Step
    # 3b, and it must run strictly after that encryption migration (it
    # ALTERs the same encrypted columns' table).
    from loan_manager.infrastructure.migrations.add_report_proposal_columns import (
        needs_migration as needs_report_proposal_migration,
    )

    if needs_report_proposal_migration(DB_PATH):
        logger.error("Database predates report proposals (KCH-242) — refusing to start")
        app_dir = Path(__file__).resolve().parent.parent
        _, cd_cmd = recovery_commands(DB_PATH, app_dir)
        print(
            f"""
Cannot start Loan Manager.

{DB_PATH}
was created before report proposals (KCH-242) became part of the schema, so
it is missing columns the app now expects on `reports` and `report_records`.

This is NOT done automatically. It rebuilds `report_records` in place, which
is a one-way schema change on your only copy of the loan book, and that is
not a decision this program should make silently.

A backup will be written alongside the database before anything is changed,
the same way Step 3b's encryption migration writes one.

Run the migration, then start Loan Manager again:

    {cd_cmd}
    python -m loan_manager.infrastructure.migrations.add_report_proposal_columns --db "{DB_PATH}"
""",
            file=sys.stderr,
        )
        sys.exit(1)

    # Step 3d (ARB D-19, lane I): bring the ledger to the latest Alembic
    # revision (reports.owner_edited, metrics tables). Every read of `reports`
    # names owner_edited, so a failed upgrade (a locked file, a read-only
    # disk) must stop start-up here, not be logged and ignored. After 3c so a
    # pre-KCH-242 ledger is refused first.
    from loan_manager.infrastructure.alembic_migrations import LedgerUpgradeBusyError

    try:
        container.upgrade_ledger()
    except LedgerUpgradeBusyError:
        refuse_ledger_busy()
    except Exception as exc:  # noqa: BLE001 - reported, then refuse to start
        logger.error("Ledger upgrade failed: %s -- refusing to start", type(exc).__name__)
        print(
            f"""
Cannot start Loan Manager.

The database at
{DB_PATH}
could not be brought up to date ({type(exc).__name__}), so screens that read
reports would fail. Nothing was changed that you need to undo.

What to do:
  1. Close every other Loan Manager window and any program that has the
     database open (a backup tool, a sync folder, a database browser).
  2. Make sure the folder is on a local disk and is not read-only.
  3. Start Loan Manager again. If it fails the same way, send the log at
     {LOG_FILE}
     (it names the error type only, never your data).
""",
            file=sys.stderr,
        )
        sys.exit(1)

    # Step 3d2 (lane W-ACCT, Q147): finish a key rotation that was cut off, and rotate the
    # master key when 90 days have passed (after a backup). Never raises and shows nothing: a
    # rotation that cannot run is logged and the web Account page shows the banner.
    container.rotate_key_at_start()

    # Step 3e: fold raw metrics older than 90 days, start timing use cases.
    # Never raises: a metrics fault must not stop the app.
    container.start_metrics()

    # From here a background metrics writer runs. However the app ends (the window closes, a
    # step raises), it is stopped and joined BEFORE the engine is disposed and the process
    # exits: a daemon thread committing while the interpreter finalises can crash SQLite.
    api = None
    try:
        # Step 4: Recompute statuses on launch
        recompute_statuses(container)
        # Step 4a (Q130): expired reports go before the window lists them, in both modes
        purge_expired_at_start(container)

        # Step 5: Launch UI
        from PySide6.QtWidgets import QApplication

        from loan_manager.presentation.main_window import MainWindow
        from loan_manager.presentation.themes.theme_manager import ThemeManager

        app = QApplication(sys.argv)

        saved_theme = _load_saved_theme()
        custom_colours = _load_custom_colours()
        ThemeManager.apply_theme(saved_theme, app, custom_colours or None)

        window = MainWindow(container, ThemeManager)
        window.show()

        # Step 6 (wave 4, Q84): the web API, in this process, from the same Container.
        if not args.no_api:
            api = start_web_api(container, window, recovery_pending=recovery_pending)
        exit_code = _run_event_loop(app, api)
    finally:
        # The API stops first (it joins within 5 s), then the Container is shut down once.
        if api is not None:
            api.stop()
        container.shutdown()
    sys.exit(exit_code)


def _load_saved_theme() -> str:
    import json

    from loan_manager.config import SETTINGS_FILE
    if SETTINGS_FILE.exists():
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).get("theme", "dark")
        except Exception as exc:  # noqa: BLE001 - a bad settings file must not stop the start
            # The error type only: the file's text never goes to the log.
            logger.warning("Settings not read, the default theme is used: %s", type(exc).__name__)
    return "dark"


def _load_custom_colours() -> dict:
    import json

    from loan_manager.config import SETTINGS_FILE
    if SETTINGS_FILE.exists():
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).get("custom_colours", {})
        except Exception as exc:  # noqa: BLE001 - a bad settings file must not stop the start
            # The error type only: the file's text never goes to the log.
            logger.warning(
                "Settings not read, no custom colours are used: %s", type(exc).__name__
            )
    return {}


if __name__ == "__main__":
    main()
