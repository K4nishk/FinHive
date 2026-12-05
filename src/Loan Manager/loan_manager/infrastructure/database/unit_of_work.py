from __future__ import annotations
from types import TracebackType
from typing import Optional, Type

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from loan_manager.application.errors import LedgerBusyError
from loan_manager.application.interfaces.unit_of_work import IUnitOfWork
from loan_manager.infrastructure.database.session import SQLITE_WRITE_LOCK, is_lock_timeout
from loan_manager.infrastructure.repositories.sqlalchemy_loan_repo import SqlAlchemyLoanRepository
from loan_manager.infrastructure.repositories.sqlalchemy_report_repo import SqlAlchemyReportRepository
from loan_manager.infrastructure.repositories.sqlalchemy_meta_repo import SqlAlchemyLoanMetaRepository, SqlAlchemyReportMetaRepository
from loan_manager.infrastructure.repositories.sqlalchemy_history_repo import SqlAlchemyLoanHistoryRepository

# One advisory-lock key for the loan and report counters (the spend ledger has its own).
_LEDGER_WRITE_LOCK_KEY = 0x46_48_4C_57  # "FHLW"


class SqlAlchemyUnitOfWork(IUnitOfWork):
    def __init__(self, session: Session) -> None:
        self._session = session
        self.loans = SqlAlchemyLoanRepository(session)
        self.reports = SqlAlchemyReportRepository(session)
        self.loan_meta = SqlAlchemyLoanMetaRepository(session)
        self.history = SqlAlchemyLoanHistoryRepository(session)
        self.report_meta = SqlAlchemyReportMetaRepository(session)

    def __enter__(self) -> "SqlAlchemyUnitOfWork":
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Optional[TracebackType],
    ) -> None:
        if exc_type:
            self.rollback()
        self._session.close()

    def lock_for_write(self) -> None:
        """The write lock for this whole transaction (see `IUnitOfWork.lock_for_write`).

        SQLite: `BEGIN IMMEDIATE` through the engine's `SQLITE_WRITE_LOCK` option, as the spend
        ledger takes it. An engine made without `configure_sqlite_transactions` (a scratch
        engine in a test) has no such hook and runs unlocked: the app's own engine always has
        it. PostgreSQL: a transaction-scoped advisory lock (not run here: no database).
        """
        name = self._session.get_bind().dialect.name
        if name == "sqlite":
            try:
                self._session.connection(execution_options={SQLITE_WRITE_LOCK: True})
            except OperationalError as exc:
                if is_lock_timeout(exc):  # another writer kept the lock past the busy timeout
                    raise LedgerBusyError from None
                raise
        elif name == "postgresql":
            self._session.execute(select(func.pg_advisory_xact_lock(_LEDGER_WRITE_LOCK_KEY)))

    def commit(self) -> None:
        self._session.commit()

    def rollback(self) -> None:
        self._session.rollback()

    @property
    def session(self) -> Session:
        return self._session
