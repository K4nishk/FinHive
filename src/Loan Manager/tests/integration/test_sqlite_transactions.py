"""SAVEPOINT and rollback on the app's real SQLite engine (review decision 4).

The loan repository inserts inside a SAVEPOINT so it can retry a reference-id
clash. Under pysqlite's own transaction handling, the first SAVEPOINT of a unit
of work would start a transaction that its RELEASE then commits, so rows saved
before a later failure would survive the rollback. The engine set-up
(session.configure_sqlite_transactions) prevents that; this test guards it on
a file-backed engine, exactly as the app builds one.
"""
from __future__ import annotations

from datetime import date, datetime

from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import LoanStatus
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from sqlalchemy.orm import sessionmaker


def _loan(ref: str, name: str) -> Loan:
    now = datetime(2026, 1, 10, 9, 0)
    return Loan(
        id=None, reference_id=ReferenceId(ref), borrower_name=name, borrower_group="",
        depositor_name="dep", depositor_group=None, amount=Money(100),
        giving_date=date(2026, 1, 10), due_period=None, due_date=date(2026, 4, 10),
        status=LoanStatus.ACTIVE, is_active=True, created_at=now, updated_at=now,
    )


def test_a_rollback_undoes_every_insert_of_the_unit_of_work(tmp_path):
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    Base.metadata.create_all(engine)
    make_session = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        uow = SqlAlchemyUnitOfWork(make_session())
        uow.loans.save(_loan("2026_01_001", "alice"))
        uow.loans.save(_loan("2026_01_002", "bob"))
        uow.rollback()
        uow.session.close()

        with SqlAlchemyUnitOfWork(make_session()) as check:
            assert check.loans.get_by_reference_id("2026_01_001") is None
            assert check.loans.get_by_reference_id("2026_01_002") is None
    finally:
        engine.dispose()


def test_a_commit_still_saves_both_inserts(tmp_path):
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    Base.metadata.create_all(engine)
    make_session = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with SqlAlchemyUnitOfWork(make_session()) as uow:
            uow.loans.save(_loan("2026_01_001", "alice"))
            uow.loans.save(_loan("2026_01_002", "bob"))
            uow.commit()
        with SqlAlchemyUnitOfWork(make_session()) as check:
            assert check.loans.get_by_reference_id("2026_01_002") is not None
    finally:
        engine.dispose()
