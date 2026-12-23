from abc import ABC, abstractmethod
from types import TracebackType
from typing import Optional, Type

from loan_manager.domain.repositories.history_repository import ISecurityHistoryRepository
from loan_manager.domain.repositories.report_repository import IReportRepository
from loan_manager.domain.repositories.security_meta_repository import ISecurityMetaRepository
from loan_manager.domain.repositories.security_repository import ISecurityRepository


class IUnitOfWork(ABC):
    securities: ISecurityRepository
    reports: IReportRepository
    security_meta: ISecurityMetaRepository
    history: ISecurityHistoryRepository
    # The Deposits list (Q209): the same interfaces over its own rows and counter.
    deposits: ISecurityRepository
    deposit_meta: ISecurityMetaRepository

    @abstractmethod
    def __enter__(self) -> "IUnitOfWork": ...

    @abstractmethod
    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Optional[TracebackType],
    ) -> None: ...

    def lock_for_write(self) -> None:
        """Take the ledger's write lock for the rest of this unit of work, before its first
        read, so a check followed by a write (a pending report, a counter, a reference id)
        cannot interleave with another writer's. Call it first, on a fresh unit of work.
        The default holds no lock: a store that serialises writers itself needs none.
        Raises `LedgerBusyError` when another writer keeps the lock past the store's time-out."""
        return None

    @abstractmethod
    def commit(self) -> None: ...

    @abstractmethod
    def rollback(self) -> None: ...
