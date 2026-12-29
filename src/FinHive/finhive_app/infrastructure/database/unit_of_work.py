from __future__ import annotations

from types import TracebackType
from typing import Optional, Type

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from finhive_app.application.errors import LedgerBusyError
from finhive_app.application.interfaces.unit_of_work import IUnitOfWork
from finhive_app.infrastructure.database.models import DepositMetaModel, DepositModel
from finhive_app.infrastructure.database.session import SQLITE_WRITE_LOCK, is_lock_timeout
from finhive_app.infrastructure.repositories.sqlalchemy_history_repo import (
    SqlAlchemySecurityHistoryRepository,
)
from finhive_app.infrastructure.repositories.sqlalchemy_meta_repo import (
    SqlAlchemyReportMetaRepository,
    SqlAlchemySecurityMetaRepository,
)
from finhive_app.infrastructure.repositories.sqlalchemy_person_pan_repo import (
    SqlAlchemyPersonPanRepository,
)
from finhive_app.infrastructure.repositories.sqlalchemy_report_repo import (
    SqlAlchemyReportRepository,
)
from finhive_app.infrastructure.repositories.sqlalchemy_report_setup_repo import (
    SqlAlchemyReportSetupRepository,
)
from finhive_app.infrastructure.repositories.sqlalchemy_security_repo import (
    SqlAlchemySecurityRepository,
)

# One advisory-lock key for the security and report counters (the spend ledger has its own).
_LEDGER_WRITE_LOCK_KEY = 0x46_48_4C_57  # "FHLW"
# How long a Postgres writer waits for that lock before the ledger counts as busy: SQLite's
# default busy timeout (5 s), so both answer 503 `ledger_busy` after the same wait (lane PG).
POSTGRES_LOCK_WAIT_MS = 5000


class SqlAlchemyUnitOfWork(IUnitOfWork):
    def __init__(self, session: Session) -> None:
        self._session = session
        self.securities = SqlAlchemySecurityRepository(session)
        self.reports = SqlAlchemyReportRepository(session)
        self.security_meta = SqlAlchemySecurityMetaRepository(session)
        self.history = SqlAlchemySecurityHistoryRepository(session)
        # The Deposits list (Q209): the same repositories over its own two tables.
        self.deposits = SqlAlchemySecurityRepository(session, DepositModel)
        self.deposit_meta = SqlAlchemySecurityMetaRepository(session, DepositMetaModel)
        self.report_meta = SqlAlchemyReportMetaRepository(session)
        self.people = SqlAlchemyPersonPanRepository(session)
        self.report_setups = SqlAlchemyReportSetupRepository(session)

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
        it. PostgreSQL: a transaction-scoped advisory lock, given up after
        `POSTGRES_LOCK_WAIT_MS` (`lock_timeout`, local to the transaction): `LedgerBusyError`.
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
            try:
                self._session.execute(
                    select(func.set_config("lock_timeout", f"{POSTGRES_LOCK_WAIT_MS}ms", True))
                )
                self._session.execute(select(func.pg_advisory_xact_lock(_LEDGER_WRITE_LOCK_KEY)))
            except OperationalError as exc:
                if is_lock_timeout(exc):  # another writer held the lock past `lock_timeout`
                    raise LedgerBusyError from None
                raise

    def commit(self) -> None:
        self._session.commit()

    def rollback(self) -> None:
        self._session.rollback()

    @property
    def session(self) -> Session:
        return self._session
