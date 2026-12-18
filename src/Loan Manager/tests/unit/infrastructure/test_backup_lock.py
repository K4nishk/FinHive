"""Lane SYNC (Q125): one ledger backup at a time, and never one file name for two backups.

The two-process proof is `tests/integration/test_desktop_and_service_one_ledger.py`; these are
the lock's edges in one process (conftest points `BACKUP_DIR` at tmp_path).
"""
from __future__ import annotations

import errno
import time

import loan_manager.infrastructure.recovery.backup_service as backups
import pytest
from loan_manager.infrastructure import file_lock
from loan_manager.infrastructure.recovery.backup_service import BackupBusyError, BackupService

from tests.sqlite_support import committed_connection

pytestmark = pytest.mark.sqlite_only("the backup copies the ledger file")


@pytest.fixture
def ledger(tmp_path):
    db = tmp_path / "ledger.db"
    with committed_connection(db) as raw:
        raw.execute("CREATE TABLE t (x INTEGER)")
        raw.execute("INSERT INTO t VALUES (1)")
    return db


def test_two_backups_with_one_name_keep_both_copies(ledger):
    first = BackupService().create_backup(ledger, name="same-second")
    second = BackupService().create_backup(ledger, name="same-second")

    assert (first.name, second.name) == ("same-second.db", "same-second_2.db")
    for copy in (first, second):
        with committed_connection(copy) as raw:
            assert raw.execute("SELECT x FROM t").fetchall() == [(1,)]


def test_a_backup_waits_for_the_lock_then_gives_up_with_a_fixed_sentence(ledger, monkeypatch):
    def held(handle):
        raise OSError(errno.EAGAIN, "held by another process")

    monkeypatch.setattr(file_lock, "try_lock", held)
    monkeypatch.setattr(backups, "BACKUP_LOCK_WAIT_SECONDS", 0.1)

    began = time.monotonic()
    with pytest.raises(BackupBusyError) as caught:
        BackupService().create_backup(ledger, name="never")
    assert 0.1 <= time.monotonic() - began < 2
    assert str(caught.value) == "another Loan Manager is still making a backup"
    assert not (backups.BACKUP_DIR / "never.db").exists()


def test_a_lock_error_that_is_not_busy_is_raised_at_once(ledger, monkeypatch):
    def broken(handle):
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(file_lock, "try_lock", broken)
    monkeypatch.setattr(backups, "BACKUP_LOCK_WAIT_SECONDS", 0.3)
    began = time.monotonic()
    try:
        BackupService().create_backup(ledger, name="never")
        raised = None
    except Exception as exc:  # noqa: BLE001 - which error, and how soon, is the point
        raised = exc
    assert getattr(raised, "errno", None) == errno.ENOLCK  # not "busy": waiting cannot help
    assert time.monotonic() - began < 0.3

