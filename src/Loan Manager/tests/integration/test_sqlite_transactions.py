"""SAVEPOINT and rollback on the app's real SQLite engine (review decision 4).

The security repository inserts inside a SAVEPOINT so it can retry a reference-id
clash. Under pysqlite's own transaction handling, the first SAVEPOINT of a unit
of work would start a transaction that its RELEASE then commits, so rows saved
before a later failure would survive the rollback. The engine set-up
(session.configure_sqlite_transactions) prevents that; this test guards it on
a file-backed engine, exactly as the app builds one.
"""
from __future__ import annotations

from datetime import date, datetime

from loan_manager.domain.entities.security import Security
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from sqlalchemy.orm import sessionmaker


def _security(ref: str, name: str) -> Security:
    now = datetime(2026, 1, 10, 9, 0)
    return Security(
        id=None, reference_id=ReferenceId(ref), borrower_name=name, borrower_group="",
        depositor_name="dep", depositor_group=None, amount=Money(100),
        giving_date=date(2026, 1, 10), due_period=None, due_date=date(2026, 4, 10),
        status=SecurityStatus.ACTIVE, is_active=True, created_at=now, updated_at=now,
    )


def test_a_rollback_undoes_every_insert_of_the_unit_of_work(tmp_path):
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    Base.metadata.create_all(engine)
    make_session = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        uow = SqlAlchemyUnitOfWork(make_session())
        uow.securities.add(_security("2026_01_001", "alice"))
        uow.securities.add(_security("2026_01_002", "bob"))
        uow.rollback()
        uow.session.close()

        with SqlAlchemyUnitOfWork(make_session()) as check:
            assert check.securities.get_by_reference_id("2026_01_001") is None
            assert check.securities.get_by_reference_id("2026_01_002") is None
    finally:
        engine.dispose()


def test_a_write_after_another_connection_commits_still_saves(tmp_path):
    """A unit of work reads, another connection commits, then the first one
    writes. In WAL the write must not fail with `database is locked`. It did
    when every transaction began at the first SELECT: the read snapshot went
    stale (Opus review, 2026-12-01). The Ask FinHive worker commits turns
    while the UI thread has a unit of work open, so this happens for real."""
    path = tmp_path / "ledger.db"
    engine_a, engine_b = create_sqlite_engine(path), create_sqlite_engine(path)
    Base.metadata.create_all(engine_a)
    try:
        uow_a = SqlAlchemyUnitOfWork(sessionmaker(bind=engine_a, expire_on_commit=False)())
        assert uow_a.securities.get_by_reference_id("2026_01_002") is None
        with SqlAlchemyUnitOfWork(sessionmaker(bind=engine_b, expire_on_commit=False)()) as uow_b:
            uow_b.securities.add(_security("2026_01_001", "bob"))
            uow_b.commit()
        uow_a.securities.add(_security("2026_01_002", "alice"))
        uow_a.commit()
        uow_a.session.close()

        with SqlAlchemyUnitOfWork(sessionmaker(bind=engine_a)()) as check:
            assert check.securities.get_by_reference_id("2026_01_001") is not None
            assert check.securities.get_by_reference_id("2026_01_002") is not None
    finally:
        engine_a.dispose()
        engine_b.dispose()


def test_a_commit_still_saves_both_inserts(tmp_path):
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    Base.metadata.create_all(engine)
    make_session = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with SqlAlchemyUnitOfWork(make_session()) as uow:
            uow.securities.add(_security("2026_01_001", "alice"))
            uow.securities.add(_security("2026_01_002", "bob"))
            uow.commit()
        with SqlAlchemyUnitOfWork(make_session()) as check:
            assert check.securities.get_by_reference_id("2026_01_002") is not None
    finally:
        engine.dispose()
