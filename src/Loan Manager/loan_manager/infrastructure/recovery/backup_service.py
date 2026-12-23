from __future__ import annotations

import contextlib
import sqlite3
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from loan_manager.config import BACKUP_DIR, DB_PATH
from loan_manager.infrastructure import file_lock

# How long a backup waits for one another process is making (lane SYNC: the desktop and the web
# service may both approve at once). A copy takes well under a second on a ledger.
BACKUP_LOCK_WAIT_SECONDS = 30.0
_LOCK_POLL_SECONDS = 0.02


class BackupBusyError(RuntimeError):
    """Another process held the backup lock for the whole wait. A fixed sentence, no path."""

    def __init__(self) -> None:
        super().__init__("another FinHive is still making a backup")


@contextlib.contextmanager
def backup_lock(folder: Path, wait_seconds: float | None = None) -> Iterator[None]:
    """One backup at a time across processes (lane SYNC, Q125): an exclusive lock on
    `<folder>/.backup-lock`, taken with the operating system's file lock
    (`infrastructure.file_lock`, shared with the #111 upgrade lock), which the OS drops when a
    process dies. Raises `BackupBusyError` after `wait_seconds` (default
    `BACKUP_LOCK_WAIT_SECONDS`)."""
    wait = BACKUP_LOCK_WAIT_SECONDS if wait_seconds is None else wait_seconds
    deadline = time.monotonic() + wait
    with open(folder / ".backup-lock", "a+b") as handle:  # noqa: PTH123 - the handle is locked
        while True:
            try:
                file_lock.try_lock(handle)
                break
            except OSError as exc:
                if exc.errno not in file_lock.HELD_ERRNOS:
                    raise
                if time.monotonic() >= deadline:
                    raise BackupBusyError from None
                time.sleep(_LOCK_POLL_SECONDS)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                file_lock.unlock(handle)


def _free_path(folder: Path, stem: str) -> Path:
    """`<stem>.db`, or `<stem>_2.db`, `_3`... when a backup made in the same second has it."""
    path, n = folder / f"{stem}.db", 2
    while path.exists():
        path, n = folder / f"{stem}_{n}.db", n + 1
    return path


class BackupService:
    def create_backup(self, db_path: Path | None = None, name: str | None = None) -> Path:
        """Snapshot the database via SQLite's own online backup API.

        `db_path` defaults to the configured `DB_PATH`. Was `shutil.copy2`
        before KCH-231 turned WAL journalling on: `copy2` only copies the
        main `.db` file, and in WAL mode a committed row can live solely in
        `<db>-wal` until it is checkpointed back in -- a `copy2` backup taken
        while that's the case silently drops it, no error, no short read.
        `sqlite3.Connection.backup` reads through SQLite's own backup API,
        which merges the WAL for you, and it is safe to run against a
        database another connection (the running app) has open.

        `name` is the file name without extension (default `securities_backup_<timestamp>`);
        the pre-migration backup uses it to show the revisions it sits between.
        """
        db_path = DB_PATH if db_path is None else db_path
        if not db_path.exists():
            # `sqlite3.connect()` CREATES an empty file at a path that does
            # not yet exist rather than raising -- unlike the old
            # `shutil.copy2`, which raised `FileNotFoundError` for a missing
            # source. Without this check a "backup" of a database that was
            # never created (or was moved/deleted under us) silently
            # produces an empty, useless backup file instead of failing
            # loudly (KCH-231 review 1, item 4).
            raise FileNotFoundError(f"cannot back up {db_path}: no such database file")
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        # One copy at a time, across processes, and never into a file another copy just made
        # (lane SYNC: two approvals in the same second used to write one file name).
        with backup_lock(BACKUP_DIR):
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = _free_path(BACKUP_DIR, name or f"securities_backup_{timestamp}")

            source = sqlite3.connect(str(db_path))
            try:
                dest = sqlite3.connect(str(backup_path))
                try:
                    source.backup(dest)
                finally:
                    dest.close()
            finally:
                source.close()

        return backup_path
