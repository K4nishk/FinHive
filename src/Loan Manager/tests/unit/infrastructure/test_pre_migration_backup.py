"""Wave 3, lane W0 follow-up: the ledger is copied to `backups/` before a pending Alembic
revision runs on it (0007 drops a table), and only then.

Built on the seeded pre-wave-3 ledger of `test_wave3_migrations.py`.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing

import pytest
from loan_manager.container import Container, LedgerBackupError
from loan_manager.infrastructure.database.session import DatabaseSession, create_sqlite_engine
from loan_manager.infrastructure.recovery import backup_service
from loan_manager.infrastructure.recovery.backup_service import BackupService
from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

from . import test_wave3_migrations as wave3
from .test_wave3_migrations import R0004, SimpleLedger

pytestmark = pytest.mark.sqlite_only("the pre-upgrade backup copies the ledger file")

ledger = wave3.ledger  # the seeded pre-wave-3 ledger fixture, under its own name here


@pytest.fixture
def container(ledger, monkeypatch):
    monkeypatch.setattr(DatabaseSession, "_engine", ledger.engine)
    return Container()


def _backups() -> list:
    folder = backup_service.BACKUP_DIR
    return sorted(folder.glob("*.db")) if folder.exists() else []


def _revision(ledger) -> str | None:
    with ledger.engine.connect() as connection:
        found = connection.execute(text("SELECT version_num FROM alembic_version"))
        return found.scalar_one_or_none()


def test_a_pending_upgrade_makes_exactly_one_backup_named_for_its_revisions(ledger, container):
    before = ledger.snapshot()

    container.upgrade_ledger()

    (copy,) = _backups()
    assert copy.name.startswith("pre-migration-0004-to-0018-") and copy.suffix == ".db"
    engine = create_sqlite_engine(copy)
    try:
        backup = SimpleLedger(engine, sessionmaker(bind=engine, expire_on_commit=False), copy)
        after = backup.snapshot()
        assert after["raw"] == before["raw"]  # every stored byte
        assert after["decrypted"] == before["decrypted"]  # every decrypted value
        assert "row_version" not in backup.columns("securities")  # it is the OLD schema
        assert "spend_ledger" in set(inspect(engine).get_table_names())  # what 0007 drops
    finally:
        engine.dispose()
    assert "spend_ledger" not in ledger.tables()  # and the upgrade did run


def test_no_pending_upgrade_makes_no_backup(ledger, container):
    container.upgrade_ledger()
    (first,) = _backups()

    container.upgrade_ledger()  # a normal launch: already at the head

    assert _backups() == [first]


def test_a_fresh_ledger_with_no_tables_is_not_backed_up(tmp_path, monkeypatch):
    engine = create_sqlite_engine(tmp_path / "new.db")
    monkeypatch.setattr(DatabaseSession, "_engine", engine)

    Container().upgrade_ledger()

    assert _backups() == []
    engine.dispose()


def test_a_failed_backup_stops_the_upgrade_and_leaves_the_ledger_at_its_old_revision(
    ledger, container, monkeypatch, caplog
):
    before = ledger.snapshot()

    def broken(self, db_path=None, name=None):
        raise OSError("disk full at /private/secret/place/loans.db ravindra 100000")

    monkeypatch.setattr(BackupService, "create_backup", broken)
    with caplog.at_level(logging.DEBUG), pytest.raises(LedgerBackupError) as refused:
        container.upgrade_ledger()

    assert _revision(ledger) == R0004
    assert "row_version" not in ledger.columns("securities")
    assert "spend_ledger" in ledger.tables()  # 0007 did not run
    assert ledger.snapshot() == before
    for text_ in (str(refused.value), caplog.text):
        assert "secret" not in text_ and "ravindra" not in text_
    assert refused.value.__cause__ is None and refused.value.__suppress_context__
    assert _backups() == []


def test_start_up_reports_a_failed_backup_as_a_failed_upgrade_with_the_type_name_only(
    ledger, container, monkeypatch, caplog
):
    from loan_manager.api.lifecycle import StartupError, _refuse

    monkeypatch.setattr(
        BackupService, "create_backup", lambda self, db_path=None, name=None: 1 / 0
    )
    with caplog.at_level(logging.DEBUG):
        try:
            container.upgrade_ledger()
        except Exception as exc:  # noqa: BLE001 - what lifecycle.py does
            refusal = _refuse("the ledger could not be upgraded", exc)

    assert isinstance(refusal, StartupError)
    assert "LedgerBackupError" in str(refusal)
    assert "ZeroDivision" not in str(refusal) + caplog.text
    with closing(sqlite3.connect(ledger.path)) as conn:
        assert conn.execute("select count(*) from loans").fetchone()[0] > 0
